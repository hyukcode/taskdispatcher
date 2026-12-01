import asyncio
import contextlib
import io
import threading
import unittest
from unittest.mock import patch

from prompt_toolkit.document import Document
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput

from tasker.composer import CommandCompleter, Composer
from tasker.live import LiveTui, parse_input_line
from tasker.models import Event


class CommandTests(unittest.TestCase):
    def test_commands_and_messages(self):
        self.assertEqual(parse_input_line('/'), {'type': 'noop'})
        self.assertEqual(parse_input_line(':'), {'type': 'noop'})
        self.assertEqual(parse_input_line('/allow abc'), parse_input_line(':allow abc'))
        self.assertEqual(parse_input_line('@t2 hello\nworld'),
                         {'type': 'msg', 'target': 't2', 'text': 'hello\nworld'})

    def test_completion_depends_on_mode(self):
        def names(running, text):
            return [c.text for c in CommandCompleter(running).get_completions(Document(text), None)]
        self.assertIn('/allow', names(True, '/a'))
        self.assertNotIn('/allow', names(False, '/a'))
        self.assertIn('/sessions', names(False, '/s'))
        self.assertEqual(names(True, 'explain /s'), [])
        self.assertEqual(names(True, '@cod'), ['@codex'])

    def test_approval_does_not_drop_other_agent_output(self):
        tui = LiveTui()
        tui._interactive = True
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            for request in ('one', 'two'):
                tui.emit(None, Event(source='test', kind='permission_request', data={'id': request}))
            tui.emit(None, Event(source='test', kind='text', text='first\nsecond\nthird\nfourth'))
            tui.emit(None, Event(source='test', kind='permission_result', data={'id': 'one', 'allowed': True}))
            self.assertTrue(tui.is_held)
            tui.emit(None, Event(source='test', kind='permission_result', data={'id': 'two', 'allowed': False}))
        self.assertFalse(tui.is_held)
        self.assertIn('fourth', output.getvalue())

    def test_pause_still_accepts_resume(self):
        tui = LiveTui()
        tui.pause()
        with contextlib.redirect_stdout(io.StringIO()):
            tui._submit('message')
        tui._submit('/resume')
        self.assertEqual(tui.poll_commands(0), [{'type': 'cmd', 'cmd': 'resume', 'arg': ''}])

    def test_noninteractive_output_has_no_redraw_sequences(self):
        with contextlib.redirect_stdout(io.StringIO()) as output:
            LiveTui(input_enabled=False).print_raw('plain text')
        self.assertEqual(output.getvalue(), 'plain text\n')


class EditorTests(unittest.IsolatedAsyncioTestCase):
    async def read_keys(self, keys, *, running=False):
        with create_pipe_input() as pipe:
            stopped = []
            session = Composer().session(running=running, interrupt=lambda: stopped.append(True),
                                         input=pipe, output=DummyOutput())
            task = asyncio.create_task(session.prompt_async())
            await asyncio.sleep(0.02)
            pipe.send_text(keys)
            result = await asyncio.wait_for(task, 2)
            return result, stopped

    async def test_unicode_editing(self):
        result, _ = await self.read_keys('你好ab\x1b[D\x7fZ\r')
        self.assertEqual(result, '你好Zb')

    async def test_bracketed_paste_is_one_message(self):
        result, _ = await self.read_keys('\x1b[200~line one\nline two\x1b[201~\r')
        self.assertEqual(result, 'line one\nline two')

    async def test_explicit_newline(self):
        result, _ = await self.read_keys('one\x1b\rtwo\r')
        self.assertEqual(result, 'one\ntwo')

    async def test_ctrl_c_clears_draft_then_stops(self):
        result, stopped = await self.read_keys('draft\x03\x03next\r', running=True)
        self.assertEqual(result, 'next')
        self.assertEqual(stopped, [True])

    async def test_shutdown_preserves_draft(self):
        composer = Composer()
        stop, ready = threading.Event(), threading.Event()
        with create_pipe_input() as pipe:
            session = composer.session(running=True, input=pipe, output=DummyOutput())
            with patch.object(composer, 'session', return_value=session):
                task = asyncio.create_task(composer.read_commands(stop, ready, lambda text: None, lambda: 'Working'))
                while not ready.is_set():
                    await asyncio.sleep(0.01)
                pipe.send_text('unfinished 草稿')
                await asyncio.sleep(0.05)
                stop.set()
                await asyncio.wait_for(task, 2)
        self.assertEqual(composer.draft, 'unfinished 草稿')

    async def test_eof_exits_cleanly(self):
        composer = Composer()
        stop, ready, submitted = threading.Event(), threading.Event(), []
        with create_pipe_input() as pipe:
            session = composer.session(running=True, input=pipe, output=DummyOutput())
            with patch.object(composer, 'session', return_value=session):
                task = asyncio.create_task(composer.read_commands(stop, ready, submitted.append, lambda: 'Working'))
                while not ready.is_set():
                    await asyncio.sleep(0.01)
                pipe.send_text('\x04')
                await asyncio.wait_for(task, 2)
        self.assertEqual(submitted, ['/quit'])


if __name__ == '__main__':
    unittest.main()
