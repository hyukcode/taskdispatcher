

from __future__ import annotations

import asyncio
import json
import queue
import logging
import sys
import time
import threading

from . import console
from .composer import Composer, interactive_terminal
from .approval_menu import ApprovalMenu
from .markdown_view import render_markdown
from .formatting import compact_json
from .models import Event, TaskRun


logger = logging.getLogger(__name__)

HELP = """\
输入指令（agent 运行期间随时可用；/ 与 : 前缀均支持）：

  @all <消息>          发送给当前所有运行中的 agent
  @claude <消息>       只发给 claude 执行的任务
  @codex <消息>        只发给 codex 执行的任务
  @<任务id> <消息>     发给指定任务（如 @t2 ...）
  <普通文本>            等同 @all <文本>，用于继续提要求
  :allow [<id>]        批准最近/指定工具审批请求
  :deny  [<id>]        拒绝最近/指定工具审批请求
  :approve [<id>]      人工审查点：通过
  :reject <反馈>       人工审查点：驳回（反馈注回上游重跑）
  :status              打印各任务进度、耗时和注入计数
  :plan                重新打印计划
  :stop /stop          中止当前任务并返回 tasker>（可用 /continue 继续）
  :continue            执行中无操作；结束后在 tasker> 下继续会话
  :new / :restart      执行中不可切换；结束后在 tasker> 下使用对应命令
  :pause / :resume     暂停输入转发 / 恢复
  :quit / quit / exit  终止所有运行中的 agent 并退出程序（或 Ctrl+D；Esc / 空输入 Ctrl+C 停止当前任务）
"""

_CORE_KINDS = frozenset(
    {
        "user_message",
        "text",
        "tool_use",
        "tool_result",
        "permission_request",
        "permission_result",
        "review_request",
        "review_result",
        "interaction",
        "error",
        "result",
    }
)
_DETAIL_KINDS = _CORE_KINDS | frozenset({"thinking", "system", "usage"})

APPROVAL_BANNER = "需要你的确认：/allow 批准 · /deny 拒绝；人工审查使用 /approve 或 /reject <反馈>"


def parse_input_line(raw: str) -> dict:
    s = raw.strip()
    if not s:
        return {"type": "noop"}
    if s.startswith((":", "/")):
        parts = s[1:].split(None, 1)
        if not parts:
            return {"type": "noop"}
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        return {"type": "cmd", "cmd": cmd, "arg": arg}
    if s.lower() in ("quit", "q", "exit", "/quit", "/q", "/exit"):
        return {"type": "cmd", "cmd": "quit", "arg": ""}
    if s.startswith("@"):
        parts = s[1:].split(None, 1)
        target = (parts[0] if parts else "all").lower()
        text = parts[1].strip() if len(parts) > 1 else ""
        return {"type": "msg", "target": target, "text": text}
    return {"type": "msg", "target": "all", "text": s}


class LiveTui:
    """事件展示和命令队列；输入编辑与终端恢复由 Composer 管理。"""

    def __init__(self, think_level: str = "full", input_enabled: bool = True, display_level: str = "verbose", composer: Composer | None = None):
        self.think_level = think_level
        self.input_enabled = input_enabled
        self.display_level = display_level
        self._cmds: "queue.Queue[dict]" = queue.Queue()
        self._stop = threading.Event()
        self._print_lock = threading.RLock()
        self._input_thread: threading.Thread | None = None
        self._started = False
        self._paused = False
        self._hold = threading.Event()
        self._hold.clear()
        self._event_counts: dict[str, int] = {}
        self.composer = composer or Composer()
        self.composer.approvals = ApprovalMenu()
        self._ready = threading.Event()
        self._started_at = time.monotonic()
        self._status = "Working"
        self._task_status: dict[str, tuple[str, float, float | None]] = {}
        self._pending_approvals: dict[str, str] = {}
        self._interactive = False
        self._output_hook = None
        self._previous_output_hook = None
        self._renderers = {
            "thinking": self._emit_thinking_locked,
            "tool_use": self._emit_tool_use_locked,
            "tool_result": self._emit_tool_result_locked,
            "permission_request": self._emit_permission_request_locked,
            "permission_result": self._emit_permission_result_locked,
            "review_request": self._emit_review_request_locked,
            "review_result": self._emit_review_result_locked,
            "text": self._emit_text_locked,
            "user_message": self._emit_user_message_locked,
            "error": self._emit_error_locked,
            "result": self._emit_result_locked,
            "interaction": self._emit_interaction_locked,
            "usage": self._emit_usage_locked,
            "system": self._emit_system_locked,
            "raw": self._emit_raw_locked,
        }

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        if not self.input_enabled:
            return
        self._interactive = interactive_terminal()
        if not self._interactive:
            return
        self._output_hook = self._console_hook
        self._previous_output_hook = console.set_output_hook(self._output_hook)
        self._input_thread = threading.Thread(target=self._read_loop, daemon=True, name="tui-input")
        self._input_thread.start()
        self._ready.wait(timeout=3)

    def _console_hook(self, text: str) -> None:
        self.print_raw(text)

    def _read_loop(self) -> None:
        try:
            asyncio.run(self.composer.read_commands(
                self._stop, self._ready, self._submit, self._status_text,
            ))
        except Exception:
            logger.exception("终端输入异常")
            self._cmds.put({"type": "cmd", "cmd": "stop", "arg": ""})
        finally:
            self._ready.set()

    def _submit(self, line: str | dict) -> None:
        if isinstance(line, dict):
            self._cmds.put(line)
            return
        command = parse_input_line(line)
        if self._paused and command["type"] == "msg":
            self.print_raw("消息转发已暂停，输入 /resume 恢复")
            return
        if command["type"] == "msg" and self.composer.images:
            command["images"] = self.composer.take_images()
        self._cmds.put(command)

    def _status_text(self) -> str:
        elapsed = int(time.monotonic() - self._started_at)
        status = self._status
        if self._task_status:
            active = [(tag, state) for tag, state in self._task_status.items() if state[2] is None]
            tag, (label, started, ended) = active[-1] if active else list(self._task_status.items())[-1]
            status = f"{tag} · {label}"
            elapsed = int((ended if ended is not None else time.monotonic()) - started)
        if self._hold.is_set():
            status = "等待审批 · /allow 批准 · /deny 拒绝"
            if "review_request" in self._pending_approvals.values():
                status = "等待审查 · /approve 通过 · /reject <反馈> 驳回"
        elif self._paused:
            status = "消息转发已暂停 · /resume 恢复"
        return f"• {status} · ctrl+g 审批菜单 · {elapsed}s"

    def poll_commands(self, timeout: float = 0.1) -> list[dict]:
        out: list[dict] = []
        try:
            out.append(self._cmds.get(timeout=max(0.0, timeout)))
            while True:
                out.append(self._cmds.get_nowait())
        except queue.Empty:
            pass
        return out

    # ---------- 审批状态 ----------
    def hold_for_approval(self) -> None:
        with self._print_lock:
            self._hold_for_approval_locked()

    def _hold_for_approval_locked(self) -> None:
        if self._hold.is_set():
            return
        self._hold.set()
        self._write_locked("\n" + console.paint(APPROVAL_BANNER, "bold", "yellow") + "\n")

    def release_hold(self) -> None:
        with self._print_lock:
            if not self._pending_approvals:
                self._hold.clear()

    @property
    def is_held(self) -> bool:
        return self._hold.is_set()

    # ---------- 输出 ----------
    def print_raw(self, text: str) -> None:
        with self._print_lock:
            self._write_locked(text)

    def _write_locked(self, text: str) -> None:
        # patch_stdout 在编辑器运行时把输出插入输入区上方，保留光标与草稿。
        sys.stdout.write(text + "\n")
        sys.stdout.flush()

    def emit(self, run: TaskRun | None, event: Event, source_tag: str = "") -> None:
        tag = self._event_tag(run, event, source_tag)
        kind = event.kind

        with self._print_lock:
            if run is not None:
                self._update_task_status(tag, event)

        if self.display_level == "debug":
            visible = True
        elif self.display_level == "verbose":
            visible = kind in _DETAIL_KINDS
        else:
            visible = kind in _CORE_KINDS or (
                kind == "system" and bool(event.data.get("display", False))
            )
        if not visible:
            return

        if not self._interactive:
            with self._print_lock:
                self._event_counts[kind] = self._event_counts.get(kind, 0) + 1
                text = event.text if kind in ("text", "result") else event.summary()
                console.event_line(text, source=tag)
            return

        with self._print_lock:
            self._event_counts[kind] = self._event_counts.get(kind, 0) + 1
            if kind in ("permission_request", "review_request") and not event.data.get("auto"):
                request_id = str(event.data.get("id") or tag)
                self._pending_approvals[request_id] = kind
                title = f"{tag} · {event.data.get('tool') or event.data.get('title') or '操作'}"
                self.composer.offer_approval(request_id, title, review=kind == "review_request")
                self._hold_for_approval_locked()
            elif kind in ("permission_result", "review_result"):
                request_id = str(event.data.get("id") or tag)
                self._pending_approvals.pop(request_id, None)
                self.composer.approvals.remove(request_id)
                if not self._pending_approvals:
                    self._hold.clear()
            renderer = self._renderers.get(kind, self._emit_generic_locked)
            renderer(tag, event)

    def _update_task_status(self, tag: str, event: Event) -> None:
        now = time.monotonic()
        label, started, ended = self._task_status.get(tag, ("Working", now, None))
        if event.kind == "result":
            label = "Failed" if self._result_failed(event) else "Completed"
            ended = now
        elif ended is None:
            label = {"thinking": "Thinking", "tool_use": "Running tool",
                     "error": "Error", "text": "Working"}.get(event.kind, label)
        self._task_status[tag] = (label, started, ended)

    @staticmethod
    def _result_failed(event: Event) -> bool:
        return bool(event.data.get("is_error")) or event.data.get("status") in {
            "failed", "interrupted", "cancelled",
        }

    @staticmethod
    def _event_tag(run: TaskRun | None, event: Event, source_tag: str = "") -> str:
        """让多 agent 输出具备 CLI 风格的稳定上下文标签。"""
        if source_tag:
            return source_tag
        if run is not None:
            task_id = getattr(run.task, "id", "?")
            executor = getattr(run.task, "executor", event.source)
            return f"{task_id} · {executor}"
        return event.source

    def _emit_user_message_locked(self, tag: str, event: Event) -> None:
        self._write_locked(console.paint(f"[{tag}] › {event.text}", "cyan"))

    def _emit_error_locked(self, tag: str, event: Event) -> None:
        self._write_locked(console.paint(f"[{tag}] ✗ {event.text}", "red"))

    def _emit_result_locked(self, tag: str, event: Event) -> None:
        failed = self._result_failed(event)
        label, color = ("✗ 失败", "red") if failed else ("✓ 完成", "green")
        self._write_locked(console.paint(f"[{tag}] {label}", color))
        self._write_locked(render_markdown(event.text, color=console._use_color()))

    def _emit_interaction_locked(self, tag: str, event: Event) -> None:
        self._write_locked(console.paint(f"[{tag}] · {event.text}", "magenta"))

    def _emit_system_locked(self, tag: str, event: Event) -> None:
        self._write_locked(console.paint(f"[{tag}] · {event.text}", "dim"))

    def _emit_raw_locked(self, tag: str, event: Event) -> None:
        self._write_locked(console.paint(f"[{tag}] · {event.text[:120]}", "dim"))

    def _emit_generic_locked(self, tag: str, event: Event) -> None:
        self._write_locked(f"[{tag}] [{event.kind}] {event.text[:120]}")

    def _emit_thinking_locked(self, tag: str, event: Event) -> None:
        if self.think_level == "off":
            return
        text = _oneliner(event.text)
        if self.think_level == "head":
            text = _truncate(text, 200)
        else:
            text = _truncate(text, 120)
        self._write_locked(console.paint(f"[{tag}] · {text}", "dim"))

    def _emit_tool_use_locked(self, tag: str, event: Event) -> None:
        name = event.data.get("tool", event.data.get("name", "?"))
        inp = event.data.get("input", {})
        summary = _fmt_tool_input_compact(inp)
        self._write_locked(f"[{tag}] • {name}  {summary}")

    def _emit_tool_result_locked(self, tag: str, event: Event) -> None:
        is_err = event.data.get("is_error", False)
        icon = "✗" if is_err else "└"
        text = _truncate(_oneliner(event.text), 200)
        line = f"[{tag}] {icon} {text}"
        self._write_locked(console.paint(line, "red") if is_err else line)

    def _emit_usage_locked(self, tag: str, event: Event) -> None:
        data = event.data or {}
        parts = []
        for key, label in (("input_tokens", "in"), ("output_tokens", "out"), ("total_tokens", "total"), ("cost_usd", "cost")):
            value = data.get(key)
            if value is not None:
                parts.append(f"{label}={value}")
        text = event.text or " ".join(parts) or "用量已更新"
        self._write_locked(console.paint(f"[{tag}] · {_truncate(text, 180)}", "dim"))

    def _emit_text_locked(self, tag: str, event: Event) -> None:
        lines = (event.text or "").strip().splitlines()
        if not lines:
            return
        self._write_locked(console.paint(f"• {tag}", "bold"))
        self._write_locked(render_markdown(event.text, color=console._use_color()))

    def _emit_permission_request_locked(self, tag: str, event: Event) -> None:
        if event.data.get("auto"):
            return
        tool = event.data.get("tool", "?")
        inp = event.data.get("input", {})
        req_id = event.data.get("id", "")
        self._write_locked(console.paint(f"[{tag}] ! 审批  {tool}", "bold", "yellow"))
        self._write_locked(f"  id={req_id}")
        details = inp if isinstance(inp, str) else json.dumps(inp, ensure_ascii=False, indent=2, default=str)
        self._write_locked(details)

    def _emit_permission_result_locked(self, tag: str, event: Event) -> None:
        if event.data.get("auto"):
            return
        allowed = event.data.get("allowed")
        if allowed is True:
            self._write_locked(console.paint(f"[{tag}] ✓ 已批准", "green"))
        elif allowed is False:
            self._write_locked(console.paint(f"[{tag}] ✗ 已拒绝", "red"))
        else:
            self._write_locked(f"[{tag}] ? {event.text[:120]}")

    def _emit_review_request_locked(self, tag: str, event: Event) -> None:
        node = event.data.get("node", "")
        title = event.data.get("title", "人工审查")
        self._write_locked(console.paint(f"[{tag}] ! 人工审查点 {node} — {title}", "bold", "yellow"))
        self._write_locked("         输入 :approve 通过 | :reject <反馈> 驳回重跑")
        if event.text:
            self._write_locked(f"         {_truncate(event.text, 200)}")

    def _emit_review_result_locked(self, tag: str, event: Event) -> None:
        approved = event.data.get("approved")
        if approved is True:
            self._write_locked(console.paint(f"[{tag}] ✓ 审查通过", "green"))
        elif approved is False:
            self._write_locked(console.paint(f"[{tag}] ↩ 审查驳回：{_truncate(event.text, 160)}", "yellow"))
        else:
            self._write_locked(f"[{tag}] ? 审查结果 {_truncate(event.text, 160)}")

    def pause(self) -> None:
        self._paused = True

    def resume(self) -> None:
        self._paused = False

    def stop(self) -> None:
        self._stop.set()
        if self._input_thread and self._input_thread.is_alive():
            self._input_thread.join()
        if self._output_hook is not None:
            console.restore_output_hook(self._output_hook, self._previous_output_hook)
            self._output_hook = None
            self._previous_output_hook = None
        self._interactive = False


def _truncate(text: str, width: int) -> str:
    s = text.strip().replace("\n", " ")
    return s if len(s) <= width else s[:width - 1] + "…"


def _oneliner(text: str) -> str:
    t = text.strip()
    if not t:
        return ""
    first = t.split("\n")[0].strip()
    return first[:200]


def _fmt_tool_input_compact(inp) -> str:
    if isinstance(inp, str):
        return _truncate(inp, 100)
    if isinstance(inp, dict):
        keys = []
        for k in ("command", "file_path", "description", "path", "query", "url", "message", "content", "text"):
            if k in inp:
                v = inp[k]
                if isinstance(v, str):
                    keys.append(f"{k}={_truncate(v, 50)}")
                else:
                    keys.append(f"{k}=…")
                if len(keys) >= 2:
                    break
        if not keys:
            keys = [f"{k}=…" for k in list(inp.keys())[:2]]
        return ", ".join(keys)[:100]
    return _truncate(compact_json(inp, 100), 100)
