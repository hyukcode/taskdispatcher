import asyncio
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tasker.config import Config
from tasker.live import LiveTui
from tasker.models import Event, SubTask, TaskRun
from tasker.sdk_runner import SdkClaudeRunner
from tasker.codex_app_server_runner import CodexAppServerRunner


def make_runner(cls):
    return cls(Config(), TaskRun(SubTask('t1', 'test', 'hello')), '.', Mock(), 'hello')


def test_failed_claude_then_codex_updates_status_and_freezes_finished_timer(monkeypatch, capsys):
    now = [10.0]
    monkeypatch.setattr('tasker.live.time.monotonic', lambda: now[0])
    tui = LiveTui(display_level='minimal')
    tui._interactive = True
    run = TaskRun(SubTask('t1', 'test', 'hello', executor='claude'))
    tui.emit(run, Event(kind='text', source='claude', text='starting'))
    now[0] = 15
    tui.emit(run, Event(kind='result', source='claude', text='Not logged in',
                        data={'is_error': True, 'status': 'failed'}))
    now[0] = 100
    assert 'Failed' in tui._status_text()
    assert '5s' in tui._status_text()
    assert '✓ 完成' not in capsys.readouterr().out
    run.task.executor = 'codex'
    # Even a system event hidden by minimal display must update the status.
    tui.emit(run, Event(kind='system', source='codex', text='turn/started'))
    assert 't1 · codex · Working' in tui._status_text()
    assert '0s' in tui._status_text()
    now[0] = 105
    tui.emit(run, Event(kind='result', source='codex', text='hello', data={'status': 'completed'}))
    now[0] = 200
    assert 'Completed' in tui._status_text()
    assert '5s' in tui._status_text()
    tui.composer.close()


def test_codex_buffered_answer_is_kept_without_item_completed():
    runner = make_runner(CodexAppServerRunner)
    runner._emit = Mock()
    runner._buffers['answer'] = {'kind': 'text', 'parts': ['hello', ' world']}
    runner._handle_turn_completed({'turn': {'status': 'completed'}})
    assert runner.run.output == 'hello world'
    assert runner._emit.call_args.args[0].text == 'hello world'


def test_claude_error_result_carries_failure_status():
    runner = make_runner(SdkClaudeRunner)
    runner._emit = Mock()
    runner._handle_result(SimpleNamespace(result='Not logged in', total_cost_usd=0,
        usage=None, is_error=True, permission_denials=[], stop_reason=None, terminal_reason=None))
    event = runner._emit.call_args.args[0]
    assert event.data['is_error'] is True
    assert event.data['status'] == 'failed'


@pytest.mark.parametrize('stop_early', [False, True])
def test_sdk_cleanup_runs_once_in_owning_async_task(monkeypatch, stop_early):
    entered = threading.Event()
    disconnected = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            self.owner = asyncio.current_task()
            return self

        async def __aexit__(self, *args):
            assert asyncio.current_task() is self.owner
            await asyncio.sleep(0)
            disconnected.append(True)

        async def query(self, text):
            pass

        async def receive_response(self):
            entered.set()
            if stop_early:
                await asyncio.Event().wait()
            if False:
                yield None

    monkeypatch.setattr('tasker.sdk_runner.sdk.ClaudeSDKClient', Client)
    runner = make_runner(SdkClaudeRunner)
    monkeypatch.setattr(runner, '_build_options', lambda: None)
    runner.start()
    assert entered.wait(2)
    if stop_early:
        runner.stop()
    else:
        runner._thread.join(2)
        runner.finalize()
    runner.stop()  # Repeated cleanup must remain harmless.
    assert not runner.is_alive()
    assert disconnected == [True]
    assert runner._client is None
