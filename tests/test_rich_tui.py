import asyncio
import base64
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tasker.attachments import UserInput, read_image, save_images
from tasker.approval_menu import ApprovalMenu
from tasker.approvals import ApprovalBroker
from tasker.composer import Composer
from tasker.config import Config
from tasker.markdown_view import render_markdown
from tasker.models import Session, SubTask, TaskRun
from tasker.repl import Repl
from tasker.sdk_runner import SdkClaudeRunner
from tasker.codex_app_server_runner import CodexAppServerRunner


class AttachmentTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'screen shot.png'
        Image.new('RGB', (8, 8), 'red').save(self.path)
        self.composer = Composer()
        self.addCleanup(self.composer.close)

    def test_attach_detach_and_original_can_be_deleted(self):
        self.assertTrue(self.composer.attachment_command(f'/attach "{self.path}"'))
        self.assertEqual(len(self.composer.images), 1)
        self.path.unlink()
        saved = save_images(self.composer.images, Path(self.directory.name) / 'session')
        self.assertTrue(Path(saved[0]).is_file())
        self.assertTrue(self.composer.attachment_command('/detach 1'))
        self.assertFalse(self.composer.images)

    def test_drag_drop_and_bad_image(self):
        escaped = str(self.path).replace(' ', '\\ ')
        self.assertTrue(self.composer.attachment_command(escaped))
        self.path.write_text('not an image')
        self.composer.attachment_command(f'/attach "{self.path}"')
        self.assertIn('无法读取', self.composer.notice)
        self.assertEqual(len(self.composer.images), 1)

    def test_native_formats_and_size_limit(self):
        message = UserInput('describe', (str(self.path),))
        self.assertEqual(message.codex_content()[1], {'type': 'localImage', 'path': str(self.path)})
        block = message.claude_content()[1]
        self.assertEqual(block['source']['media_type'], 'image/png')
        self.assertEqual(base64.b64decode(block['source']['data']), self.path.read_bytes())
        with patch('tasker.attachments.MAX_IMAGE_BYTES', 10):
            with self.assertRaises(ValueError):
                read_image(str(self.path))

    def test_initial_goal_persists_images_before_execution(self):
        cfg = Config()
        cfg.session.dir = str(Path(self.directory.name) / 'sessions')
        cfg.session.workspace_dir = str(Path(self.directory.name) / 'workspace')
        repl = Repl(cfg)
        self.addCleanup(repl.composer.close)
        repl.composer.add_images([str(self.path)])
        repl.repository_dir = Path(self.directory.name)
        loop = Mock()
        with patch('tasker.repl.GoalLoop', return_value=loop), patch('tasker.repl.LiveTui'), patch.object(repl, '_show_final'):
            repl._run_goal('describe image')
        saved = repl.store.load(repl.session.session_id)
        self.assertTrue(Path(saved.state['image_attachments'][0]).is_file())
        self.assertFalse(repl.composer.images)
        loop.run_goal.assert_called_once()

    def test_codex_initial_turn_contains_attachment(self):
        runner = CodexAppServerRunner(Config(), TaskRun(SubTask('a', 't', 'd')), '.', lambda *args: None, 'goal')
        runner.images = (str(self.path),)
        responses = [{}, {'result': {'thread': {'id': 'thread'}}}, {'result': {'turn': {'id': 'turn'}}}]
        with patch.object(runner, '_await_response', side_effect=responses), patch.object(runner, '_write', return_value=True) as write:
            runner._handshake(Mock())
        turn = next(call.args[0] for call in write.call_args_list if call.args[0].get('method') == 'turn/start')
        self.assertEqual(turn['params']['input'][1]['path'], str(self.path))
        self.assertTrue(runner._handshake_ok)

    def test_unmatched_injection_restores_attachments(self):
        cfg = Config()
        cfg.session.dir = str(Path(self.directory.name) / 'sessions')
        cfg.session.workspace_dir = str(Path(self.directory.name) / 'workspace')
        repl = Repl(cfg)
        self.addCleanup(repl.composer.close)
        repl.session = Session(session_id='session')
        loop = Mock()
        loop.send_message.return_value = []
        repl._handle_command({'type': 'msg', 'target': 't2', 'text': 'look', 'images': (str(self.path),)}, loop, Mock())
        self.assertEqual(repl.composer.images, [str(self.path)])
        saved_images = loop.send_message.call_args.args[2]
        self.assertTrue(Path(saved_images[0]).is_file())
        self.assertNotEqual(saved_images[0], str(self.path))

    def test_codex_queue_steer_and_followup_keep_images(self):
        runner = CodexAppServerRunner(Config(), TaskRun(SubTask('a', 't', 'd')), '.', lambda *args: None, 'goal')
        runner.channel = Mock()
        runner.channel.is_alive.return_value = True
        runner._handshake_ok = True
        runner._thread_id, runner._turn_id, runner._turn_active = 'thread', 'turn', True
        with patch.object(runner, '_write', return_value=True) as write:
            self.assertTrue(runner.send_message('look', (str(self.path),)))
            runner._drain_input_queue()
            payload = write.call_args.args[0]
            self.assertEqual(payload['method'], 'turn/steer')
            self.assertEqual(payload['params']['input'][1]['type'], 'localImage')
            runner._turn_active = False
            runner.send_message('again', (str(self.path),))
            runner._drain_input_queue()
            payload = write.call_args.args[0]
            self.assertEqual(payload['method'], 'turn/start')
            self.assertEqual(payload['params']['input'][1]['path'], str(self.path))


class RenderingAndApprovalTests(unittest.TestCase):
    def test_markdown_renders_table_code_and_link_at_narrow_width(self):
        text = '# Heading\n\n**bold** and [docs](https://example.com)\n\n- first\n- second\n\n| A | B |\n|---|---|\n| x | y |\n\n```python\nprint("ok")\n```'
        output = render_markdown(text, width=40, color=False)
        for value in ('Heading', 'bold', 'first', 'second', 'print', 'ok', 'docs'):
            self.assertIn(value, output)
        self.assertNotIn('```', output)
        self.assertNotIn('**bold**', output)
        self.assertNotIn('\x1b', output)
        self.assertTrue(all(len(line) <= 40 for line in output.splitlines()))

    def test_request_ids_queue_and_duplicate_submission(self):
        menu = ApprovalMenu()
        menu.add('one', 'shell')
        menu.add('two', 'review', review=True)
        menu.move(-1)
        decision = menu.choose()
        self.assertEqual(decision['id'], 'one')
        self.assertTrue(decision['allowed'])
        self.assertEqual(menu.current().id, 'two')
        self.assertFalse(menu.choose()['allowed'])
        self.assertIsNone(menu.choose())
        menu.remove('one')
        menu.retry('two')
        menu.hidden = False
        self.assertEqual(menu.current().id, 'two')

    def test_broker_registered_before_menu_can_resolve(self):
        broker = ApprovalBroker(Config().approval)
        result = broker.wait_decision('fast', kind='permission', timeout=0.1,
                                     on_ready=lambda: broker.resolve('fast', allowed=True))
        self.assertEqual(result, (True, True, ''))

    def test_repl_decision_cannot_resolve_another_request(self):
        repl = Repl.__new__(Repl)
        repl.broker = ApprovalBroker(Config().approval)
        resolved = Mock()
        repl.broker.register_async('other', kind='permission', resolver=resolved)
        tui = Mock()
        repl._handle_command({'type': 'decision', 'id': 'expired', 'allowed': True}, Mock(), tui)
        resolved.assert_not_called()
        self.assertEqual(repl.broker.pending_ids, ['other'])


class RichEditorTests(unittest.IsolatedAsyncioTestCase):
    async def test_menu_preserves_draft_and_resolves_exact_id(self):
        composer = Composer()
        self.addCleanup(composer.close)
        composer.approvals.add('request-id', 'shell')
        selected = []
        with create_pipe_input() as pipe:
            session = composer.session(running=True, decision=selected.append, input=pipe, output=DummyOutput())
            task = asyncio.create_task(session.prompt_async(default='draft'))
            await asyncio.sleep(0.02)
            pipe.send_text('\x1b[A\r')
            await asyncio.sleep(0.03)
            self.assertEqual(selected[0]['id'], 'request-id')
            self.assertTrue(selected[0]['allowed'])
            self.assertEqual(session.default_buffer.text, 'draft')
            pipe.send_text('\r')
            self.assertEqual(await asyncio.wait_for(task, 2), 'draft')

    async def test_new_approval_does_not_steal_draft_submission(self):
        composer = Composer()
        self.addCleanup(composer.close)
        decisions = []
        with create_pipe_input() as pipe:
            session = composer.session(running=True, decision=decisions.append, input=pipe, output=DummyOutput())
            task = asyncio.create_task(session.prompt_async(default='正在输入'))
            await asyncio.sleep(0.02)
            composer.offer_approval('new', 'shell')
            self.assertIsNone(composer.approvals.current())
            pipe.send_text('消息\r')
            self.assertEqual(await asyncio.wait_for(task, 2), '正在输入消息')
        self.assertFalse(decisions)
        composer.approvals.hidden = False
        self.assertEqual(composer.approvals.current().id, 'new')

    async def test_image_only_submission(self):
        composer = Composer()
        self.addCleanup(composer.close)
        with patch('tasker.composer.ImageGrab.grabclipboard', return_value=Image.new('RGB', (4, 4))):
            await composer.paste_image()
        with create_pipe_input() as pipe:
            session = composer.session(input=pipe, output=DummyOutput())
            task = asyncio.create_task(session.prompt_async())
            await asyncio.sleep(0.02)
            pipe.send_text('\r')
            self.assertIn('图片', await asyncio.wait_for(task, 2))
        self.assertEqual(len(composer.images), 1)

    async def test_review_feedback_restores_original_draft(self):
        composer = Composer()
        self.addCleanup(composer.close)
        composer.approvals.add('review', 'Review', review=True)
        selected = []
        with create_pipe_input() as pipe:
            session = composer.session(running=True, decision=selected.append, input=pipe, output=DummyOutput())
            task = asyncio.create_task(session.prompt_async(default='original'))
            await asyncio.sleep(0.02)
            pipe.send_text('\rneed tests\r')
            await asyncio.sleep(0.03)
            self.assertEqual(selected[0]['feedback'], 'need tests')
            self.assertFalse(selected[0]['allowed'])
            self.assertEqual(session.default_buffer.text, 'original')
            pipe.send_text('\r')
            self.assertEqual(await asyncio.wait_for(task, 2), 'original')

    async def test_clipboard_image_and_claude_sdk_input(self):
        composer = Composer()
        self.addCleanup(composer.close)
        with patch('tasker.composer.ImageGrab.grabclipboard', return_value=Image.new('RGB', (4, 4))):
            await composer.paste_image()
        self.assertEqual(len(composer.images), 1)
        runner = SdkClaudeRunner(Config(), TaskRun(SubTask('a', 't', 'd')), '.', lambda *args: None, 'goal')
        runner._query_lock = asyncio.Lock()
        received = []
        class Client:
            async def query(self, stream):
                async for message in stream:
                    received.append(message)
        await runner._query(Client(), UserInput('look', tuple(composer.images)))
        self.assertEqual(received[0]['message']['content'][1]['type'], 'image')
        self.assertEqual(received[0]['message']['role'], 'user')

    async def test_clipboard_error_keeps_text_workflow(self):
        composer = Composer()
        self.addCleanup(composer.close)
        with patch('tasker.composer.ImageGrab.grabclipboard', side_effect=OSError('unavailable')):
            await composer.paste_image()
        self.assertFalse(composer.images)
        self.assertIn('/attach', composer.notice)


if __name__ == '__main__':
    unittest.main()
