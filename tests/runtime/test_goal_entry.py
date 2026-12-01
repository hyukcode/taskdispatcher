from unittest.mock import Mock

import pytest

from tasker.approvals import ApprovalBroker
from tasker.config import Config
from tasker.execution_lease import LeaseHeldError
from tasker.goal_loop import GoalLoop
from tasker.models import Plan, Session, SubTask
from tasker.session import SessionStore


def setup_loop(tmp_path, planner=None):
    cfg = Config()
    cfg.session.dir = str(tmp_path / 'sessions')
    cfg.session.workspace_dir = str(tmp_path / 'workspace')
    cfg.session.lease_ttl_seconds = 10
    cfg.session.lease_heartbeat_seconds = 1
    store = SessionStore(cfg.session)
    loop = GoalLoop(cfg, ApprovalBroker(cfg.approval), store, planner=planner,
                    evaluator=lambda *args: {'achieved': True, 'feedback': 'done'})
    return loop, store


def test_public_goal_entry_acquires_lease_executes_and_releases(tmp_path, monkeypatch):
    loop, store = setup_loop(tmp_path)
    session = Session(session_id='entry', goal='test')

    def plan(goal, state):
        with pytest.raises(LeaseHeldError):
            with store.execution_lease(session.session_id):
                pass
        return Plan(objective=goal, tasks=[SubTask('task1', 'Test', 'Test entry')])

    loop.planner = plan
    monkeypatch.setattr(loop, '_execute', lambda *args, **kwargs: 'task completed')
    result = loop.run_goal('test', session)
    assert result.status == 'goal_achieved'
    assert store.load('entry').status == 'goal_achieved'
    assert store.load_plan('entry').nodes[0].id == 'task1'
    with store.execution_lease('entry') as lease:
        assert lease.acquired
        assert lease.ttl_seconds == 10
        assert lease.heartbeat_seconds == 1


def test_occupied_session_does_not_start_planning(tmp_path):
    planner = Mock()
    loop, store = setup_loop(tmp_path, planner)
    session = Session(session_id='entry')
    with store.execution_lease('entry'):
        assert loop.run_goal('test', session) is session
    planner.assert_not_called()


def test_unexpected_failure_releases_execution_lease(tmp_path, monkeypatch):
    loop, store = setup_loop(tmp_path)
    monkeypatch.setattr(loop, '_run_goal_locked', Mock(side_effect=RuntimeError('failure')))
    with pytest.raises(RuntimeError, match='failure'):
        loop.run_goal('test', Session(session_id='entry'))
    with store.execution_lease('entry') as lease:
        assert lease.acquired


def test_store_lease_validates_id_and_propagates_lost_callback(tmp_path):
    _, store = setup_loop(tmp_path)
    callback = Mock()
    lease = store.execution_lease('entry', on_lost=callback)
    assert lease.on_lost is callback
    with pytest.raises(ValueError):
        store.execution_lease('../escape')


def test_goal_entry_runs_graph_and_checkpoint_with_local_runner(tmp_path, monkeypatch):
    from tasker.runner_base import RunnerBase

    class LocalRunner(RunnerBase):
        def _run_transport(self):
            self.run.output = 'local task completed'
            self.run.exit_code = 0

    loop, store = setup_loop(tmp_path, lambda goal, state: Plan(
        objective=goal, tasks=[SubTask('task1', 'Test', 'Local execution')],
    ))
    loop.cfg.memory.long_term_dir = str(tmp_path / 'long-term')
    monkeypatch.setattr('tasker.graph_executor.create_runner',
                        lambda executor, *args, **kwargs: LocalRunner(*args, **kwargs))
    result = loop.run_goal('test', Session(session_id='entry'))
    assert result.status == 'goal_achieved', result.state
    assert store.load('entry').task_runs['task1']['output'] == 'local task completed'
    with store.execution_lease('entry') as lease:
        assert lease.acquired
