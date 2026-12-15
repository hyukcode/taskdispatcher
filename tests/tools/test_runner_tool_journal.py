"""Native backend facts must survive display loss without re-executing tools."""
import pytest

from tasker.approvals import ApprovalBroker
from tasker.artifact_store import ArtifactStore
from tasker.config import Config
from tasker.domain.tool_call import ToolCallStatus
from tasker.graph_executor import GraphExecutor
from tasker.models import CompiledGraph, Event, SubTask, TaskRun
from tasker.runner_factory import create_runner
from tasker.sdk_runner import sdk
from tasker.tool_journal import ToolJournal


@pytest.fixture(params=["claude", "codex"])
def wired_runner(request, tmp_path):
    cfg = Config()
    cfg.artifacts.threshold_chars = 500
    cfg.artifacts.preview_chars = 100
    task = SubTask(id="t1", title="test", description="test", executor=request.param)
    journal = ToolJournal(tmp_path / "sessions", session_id="s1")
    artifacts = ArtifactStore(workspace_root=tmp_path / "workspace", session_id="s1")
    graph = GraphExecutor(
        cfg, CompiledGraph(nodes=[task], entry="t1"), ApprovalBroker(cfg.approval),
        workdir=tmp_path, session_id="s1", tool_journal=journal,
        artifact_store=artifacts,
    )
    runner = create_runner(
        request.param, cfg, TaskRun(task=task, attempt_id="attempt1"),
        str(tmp_path), lambda *_: None, "test",
        tool_policy=graph.tool_policy, tool_runtime=graph.tool_runtime,
    )
    return runner, journal, artifacts


def start_tool(runner):
    if runner.source == "claude":
        runner._handle_block(sdk.ToolUseBlock(id="call1", name="Read", input={"file_path": "test.txt"}))
    else:
        runner._handle_item_started({"item": {
            "id": "call1", "type": "commandExecution", "command": "cat test.txt",
        }})


def finish_tool(runner, output="ok", failed=False):
    if runner.source == "claude":
        runner._handle_block(sdk.ToolResultBlock(tool_use_id="call1", content=output, is_error=failed))
    else:
        runner._handle_item_completed({"item": {
            "id": "call1", "type": "commandExecution", "aggregatedOutput": output,
            "status": "failed" if failed else "completed",
        }})


def test_backend_result_and_artifact_survive_full_display_queue(wired_runner):
    runner, journal, artifacts = wired_runner
    start_tool(runner)
    assert journal.list_all()[0].status == ToolCallStatus.RUNNING
    while not runner._event_queue.full():
        runner._event_queue.put_nowait(Event(kind="raw", source=runner.source))
    output = "result " * 100
    finish_tool(runner, output)
    record, = journal.list_all()
    assert record.status == ToolCallStatus.SUCCESS
    assert record.result.artifact_ids
    artifact = artifacts.load(task_id="t1", artifact_id=record.result.artifact_ids[0])
    assert artifacts.read_text(artifact) == output
    assert runner._dropped_events == 1


def test_duplicate_start_does_not_overwrite_finished_record(wired_runner):
    runner, journal, _ = wired_runner
    start_tool(runner)
    finish_tool(runner, "original")
    start_tool(runner)
    finish_tool(runner, "duplicate")
    record, = journal.list_all()
    assert record.result.output == "original"
    assert record.status == ToolCallStatus.SUCCESS


def test_backend_failure_is_not_success(wired_runner):
    runner, journal, _ = wired_runner
    start_tool(runner)
    finish_tool(runner, "failed", failed=True)
    assert journal.list_all()[0].status == ToolCallStatus.FAILED


def test_transport_exit_marks_unfinished_call_unknown(wired_runner, monkeypatch):
    runner, journal, _ = wired_runner

    def interrupted_transport():
        start_tool(runner)
        raise ConnectionError("transport lost")

    monkeypatch.setattr(runner, "_run_transport", interrupted_transport)
    runner._run_guarded()
    record, = journal.list_all()
    assert record.status == ToolCallStatus.UNKNOWN
    assert not record.result.retryable
    assert runner.run.status == "failed"


def test_failed_result_persistence_keeps_call_pending(wired_runner, monkeypatch):
    runner, journal, _ = wired_runner
    start_tool(runner)

    def fail_write(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(runner.tool_runtime, "complete_backend", fail_write)
    with pytest.raises(OSError, match="disk full"):
        finish_tool(runner)
    assert "call1" in runner._prepared_tool_calls
    assert journal.list_all()[0].status == ToolCallStatus.RUNNING


@pytest.mark.parametrize("persist_runs", [True, False])
def test_goal_loop_wires_journal_only_for_persisted_execution(tmp_path, monkeypatch, persist_runs):
    from tasker.config import SessionConfig
    from tasker.goal_loop import GoalLoop
    from tasker.models import Session
    from tasker.session import SessionStore

    cfg = Config()
    cfg.memory.enabled = False
    cfg.session = SessionConfig(
        dir=str(tmp_path / "sessions"), workspace_dir=str(tmp_path / "workspace"),
    )
    loop = GoalLoop(cfg, ApprovalBroker(cfg.approval), SessionStore(cfg.session))
    task = SubTask(id="t1", title="test", description="test")
    graph = CompiledGraph(nodes=[task], entry="t1")
    seen = []

    def inspect_execution(executor):
        seen.append(executor.tool_runtime)
        return []

    monkeypatch.setattr(GraphExecutor, "execute", inspect_execution)
    loop._execute_graph(graph, Session(session_id="s1", goal="test", plan_signature="plan1"), persist_runs=persist_runs)
    assert (seen[0] is not None) == persist_runs
    if persist_runs:
        assert seen[0].journal.session_id == "s1"
        assert seen[0].artifact_store is not None


def test_filtered_display_reuses_original_artifact(wired_runner):
    runner, journal, artifacts = wired_runner
    start_tool(runner)
    output = "x" * 5000 + "\nERROR: missing file\n" + "z" * 5000
    finish_tool(runner, output)
    record, = journal.list_all()
    event, = [e for e in runner._event_queue.queue if e.kind == "tool_result"]
    artifact, = artifacts.list_for_task("t1")
    assert event.data["artifact_ids"] == [artifact.id] == list(record.result.artifact_ids)
    assert event.data["artifact"] == artifact.relative_path
    assert artifacts.read_text(artifact) == output
    assert "missing file" in event.text
    assert len(event.text) <= runner.cfg.runtime.max_tool_result_chars
