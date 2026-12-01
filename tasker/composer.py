"""共享输入编辑器；终端细节交给 prompt_toolkit，业务命令由 REPL 处理。"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import os
import sys
from pathlib import Path
import tempfile

from PIL import Image, ImageGrab

from .attachments import MAX_IMAGES, image_path, save_images
from .approval_menu import ApprovalMenu

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import Completer, Completion
from prompt_toolkit.history import InMemoryHistory
from prompt_toolkit.filters import Condition
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.styles import Style


IDLE_COMMANDS = {
    'new': '开始新目标', 'plan': '只生成计划', 'sessions': '历史会话',
    'status': '任务状态', 'resume': '恢复会话', 'continue': '继续当前会话',
    'restart': '重跑指定任务', 'delete': '删除会话', 'restore': '恢复已删除会话',
    'attach': '添加图片路径', 'detach': '移除图片序号', 'replan': '重新规划', 'config': '查看配置', 'help': '帮助', 'quit': '退出',
}
RUNNING_COMMANDS = {
    'attach': '添加图片路径', 'detach': '移除图片序号', 'status': '任务状态', 'plan': '查看计划', 'stop': '停止当前任务',
    'allow': '批准工具操作', 'deny': '拒绝工具操作',
    'approve': '通过人工审查', 'reject': '驳回并提供反馈',
    'pause': '暂停消息转发', 'resume': '恢复消息转发',
    'help': '帮助', 'quit': '停止并退出',
}


def interactive_terminal() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('TERM') != 'dumb'


class CommandCompleter(Completer):
    def __init__(self, running: bool):
        self.commands = RUNNING_COMMANDS if running else IDLE_COMMANDS
        self.running = running

    def get_completions(self, document, complete_event):
        prefix = document.text_before_cursor
        if not prefix or any(c.isspace() for c in prefix):
            return
        if prefix[0] in '/:':
            choices = {prefix[0] + name: hint for name, hint in self.commands.items()}
        elif prefix[0] == '@' and self.running:
            choices = {'@all': '所有活跃任务', '@claude': 'Claude 任务', '@codex': 'Codex 任务'}
        else:
            return
        for name, hint in choices.items():
            if name.startswith(prefix):
                yield Completion(name, start_position=-len(prefix), display_meta=hint)


class Composer:
    """共享草稿、附件与审批展示状态；不依赖调度器或执行器。"""

    def __init__(self):
        self.history = InMemoryHistory()
        self.draft = ''
        self.images: list[str] = []
        self.image_names: dict[str, str] = {}
        self.notice = ''
        self.approvals = ApprovalMenu()
        self._image_dir = None
        self._feedback = None
        self._saved_draft = ''
        self._generation = 0
        self._active_buffer = None

    def offer_approval(self, request_id: str, title: str, *, review=False):
        editing = self._active_buffer is not None and bool(self._active_buffer.text)
        already_open = self.approvals.current() is not None
        self.approvals.add(request_id, title, review=review)
        if editing and not already_open:
            self.approvals.hidden = True  # 新请求不抢走正在编辑的草稿。

    def close(self):
        if self._image_dir is not None:
            self._image_dir.cleanup()
            self._image_dir = None

    def image_directory(self) -> Path:
        if self._image_dir is None:
            self._image_dir = tempfile.TemporaryDirectory(prefix='tasker-images-')
        return Path(self._image_dir.name)

    def add_images(self, paths):
        if len(self.images) + len(paths) > MAX_IMAGES:
            raise ValueError('每条消息最多附加 5 张图片')
        saved = save_images(paths, self.image_directory())
        for original, stored in zip(paths, saved):
            self.image_names[stored] = image_path(original).name
        self.images = list(dict.fromkeys([*self.images, *saved]))
        self.notice = ''

    def take_images(self) -> tuple[str, ...]:
        images = tuple(self.images)
        self.images.clear()
        self._generation += 1
        return images

    def restore_images(self, paths):
        self.images = list(dict.fromkeys([*paths, *self.images]))

    def attachment_command(self, text: str) -> bool:
        parts = text.strip().split(None, 1)
        if not parts:
            return False
        command = parts[0].lstrip('/:')
        try:
            if parts[0].startswith(('/', ':')) and command == 'attach':
                if len(parts) < 2:
                    raise ValueError('用法：/attach 图片路径')
                self.add_images([parts[1]])
                return True
            if parts[0].startswith(('/', ':')) and command == 'detach':
                index = int(parts[1]) - 1 if len(parts) == 2 else len(self.images) - 1
                if not 0 <= index < len(self.images):
                    raise ValueError('图片序号不存在')
                self.images.pop(index)
                self.notice = ''
                return True
            # 终端拖放通常粘贴一个带引号或转义空格的路径。
            candidate = text.strip().strip('"\'').lower()
            if not candidate.endswith(('.png', '.jpg', '.jpeg', '.gif', '.webp')):
                return False
            path = image_path(text)
            if path.is_file() and path.suffix.lower() in ('.png', '.jpg', '.jpeg', '.gif', '.webp'):
                self.add_images([str(path)])
                return True
        except (OSError, ValueError) as exc:
            if command not in ('attach', 'detach') and not text.startswith(('/', '~', 'file:', "'", '"')):
                return False
            self.notice = str(exc)
            return True
        return False

    async def paste_image(self):
        generation = self._generation
        try:
            image = await asyncio.to_thread(ImageGrab.grabclipboard)
            if generation != self._generation or self._feedback is not None:
                return  # 粘贴完成前已经发送或清空草稿，不把图片附到下一条消息。
            if isinstance(image, Image.Image):
                path = self.image_directory() / 'clipboard.png'
                image.save(path, 'PNG')
                self.add_images([str(path)])
            elif isinstance(image, list):
                self.add_images(image)
            else:
                self.notice = '剪贴板中没有图片；文本请使用终端粘贴快捷键'
        except (OSError, ValueError, NotImplementedError) as exc:
            self.notice = f'无法粘贴图片：{exc}；可使用 /attach 路径'

    def session(self, *, running=False, status=lambda: '', interrupt=None, decision=None, **kwargs):
        keys = KeyBindings()

        @keys.add('enter')
        def submit(event):
            buffer = event.current_buffer
            if self._feedback is not None:
                if buffer.text.strip():
                    self._feedback['feedback'] = buffer.text.strip()
                    decision(self._feedback)
                    self._feedback = None
                    buffer.text = self._saved_draft
                    buffer.cursor_position = len(buffer.text)
                return
            if running and self.approvals.current() is not None:
                selected = self.approvals.choose()
                if selected is None:
                    return
                if selected['review'] and not selected['allowed']:
                    self._feedback = selected
                    self._saved_draft = buffer.text
                    buffer.reset()
                else:
                    decision(selected)
                return
            if self.attachment_command(buffer.text):
                buffer.reset()
                return
            if buffer.text.strip() or self.images:
                if not buffer.text.strip():
                    buffer.text = '请分析附件中的图片。'
                self._generation += 1
                buffer.validate_and_handle()

        menu_active = Condition(lambda: running and self._feedback is None and self.approvals.current() is not None)

        @keys.add('up', filter=menu_active)
        def previous_choice(event):
            self.approvals.move(-1)

        @keys.add('down', filter=menu_active)
        def next_choice(event):
            self.approvals.move(1)

        @keys.add('c-g')
        def show_approvals(event):
            self.approvals.hidden = False

        @keys.add('c-v')
        def paste_image(event):
            event.app.create_background_task(self.paste_image())

        @keys.add('escape', 'enter')
        @keys.add('c-j')
        def newline(event):
            event.current_buffer.insert_text('\n')

        @keys.add('c-c')
        def cancel(event):
            if self._feedback is not None or self.approvals.current() is not None:
                escape(event)
            elif event.current_buffer.text or self.images:
                event.current_buffer.reset()
                self.take_images()
            elif running:
                interrupt()
            else:
                event.app.exit(exception=KeyboardInterrupt())

        @keys.add('escape')
        def escape(event):
            if self._feedback is not None:
                self.approvals.retry(self._feedback['id'])
                self._feedback = None
                event.current_buffer.text = self._saved_draft
                return
            if running and self.approvals.current() is not None:
                self.approvals.hidden = True
            elif event.current_buffer.complete_state:
                event.current_buffer.cancel_completion()
            elif running:
                interrupt()

        def message():
            rows = [status()] if running else []
            rows.extend(f'[Image {index}] {self.image_names.get(path, Path(path).name)}'
                        for index, path in enumerate(self.images, 1))
            if self.notice:
                rows.append(self.notice)
            if self._feedback is not None:
                rows.append('请填写驳回原因 · enter 提交 · esc 取消（原草稿已保留）')
            elif running:
                rows.append(self.approvals.render())
            heading = '\n'.join(row for row in rows if row)
            return [('class:status', heading + '\n' if heading else ''), ('class:prompt', '› ')]

        hints = ' enter 发送 · alt+enter 换行 · ↑ 历史 · / 命令 · ctrl+v 图片'
        hints += ' · esc 停止' if running else ' · ctrl+d 退出'
        session = PromptSession(
            message=message, multiline=True, history=self.history,
            key_bindings=keys, completer=CommandCompleter(running),
            complete_while_typing=True, reserve_space_for_menu=4,
            prompt_continuation='  ', bottom_toolbar=hints,
            placeholder='发送补充要求，或 @任务id 定向发送' if running else '输入一个目标，让 tasker 开始工作',
            refresh_interval=0.25, mouse_support=False,
            style=Style.from_dict({'prompt': 'bold', 'status': 'italic',
                                   'bottom-toolbar': 'noreverse',
                                   'bottom-toolbar.text': 'noreverse'}),
            **kwargs,
        )
        self._active_buffer = session.default_buffer
        return session

    def read(self) -> str:
        if not interactive_terminal():
            while True:
                text = input('tasker> ')
                if not self.attachment_command(text):
                    return text
                print(self.notice or f'已附加 {len(self.images)} 张图片')
        session = self.session()
        with patch_stdout(raw=True):
            text = session.prompt(default=self.draft)
        self.draft = ''
        return text

    async def read_commands(self, stop, ready, submit, status):
        """取消阻塞的输入时保存草稿，退出前等待编辑器恢复终端。"""
        session = self.session(running=True, status=status, interrupt=lambda: submit('/stop'), decision=submit)
        with patch_stdout(raw=True):
            try:
                while not stop.is_set():
                    pending = asyncio.create_task(session.prompt_async(default=self.draft, pre_run=ready.set))
                    try:
                        while not pending.done() and not stop.is_set():
                            await asyncio.wait({pending}, timeout=0.1)
                        if stop.is_set():
                            self.draft = self._saved_draft if self._feedback else session.default_buffer.text
                            self._feedback = None
                            break
                        self.draft = ''
                        submit(pending.result())
                    except (EOFError, KeyboardInterrupt):
                        submit('/quit')
                        break
                    finally:
                        if not pending.done():
                            pending.cancel()
                            with suppress(asyncio.CancelledError):
                                await pending
            finally:
                ready.set()
