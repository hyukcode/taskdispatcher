import asyncio
import json

import pytest

from tasker.approvals import ApprovalBroker
from tasker.config import Config
from tasker.graph_executor import GraphExecutor
from tasker.models import CompiledGraph, SubTask, TaskRun
from tasker.registered_tools import execute_registered_tool, exposed_tools
from tasker.runner_factory import create_runner
from tasker.tool_catalog import ToolCatalog
from tasker.tool_journal import ToolJournal

ENTRY = {
    "name": "text_length", "description": "Count Unicode characters",
    "execution_mode": "tasker_local", "handler": "tasker.registered_tools:text_length",
    "access": "read_only", "side_effect": "none", "idempotency": "safe", "approval": "never",
    "input_schema": {"type": "object", "properties": {"text": {"type": "string"}},
                     "required": ["text"], "additionalProperties": False},
}


def make_runner(tmp_path, executor="codex", entry=None):
    cfg = Config()
    cfg.tools.entries = [dict(ENTRY if entry is None else entry)]
    task = SubTask(id="t1", title="test", description="test", executor=executor)
    journal = ToolJournal(tmp_path, session_id="session1")
    graph = GraphExecutor(cfg, CompiledGraph(nodes=[task], entry="t1"), ApprovalBroker(cfg.approval),
                          workdir=tmp_path, session_id="session1", tool_journal=journal)
    runner = create_runner(executor, cfg, TaskRun(task=task, attempt_id="a1"), str(tmp_path),
                           lambda *_: None, "test", tool_policy=graph.tool_policy,
                           tool_runtime=graph.tool_runtime, tool_catalog=graph.tool_catalog)
    return runner, journal


@pytest.mark.parametrize("executor", ["claude", "codex"])
def test_config_to_execution_and_journal(tmp_path, executor):
    runner, journal = make_runner(tmp_path, executor)
    assert [s.name for s in exposed_tools(runner)] == ["text_length"]
    result = execute_registered_tool(runner, "text_length", {"text": "你好abc"})
    assert not result["isError"]
    assert json.loads(result["content"][0]["text"]) == {"length": 5}
    record, = journal.list_all()
    assert record.result.success
    assert record.invocation.task_id == "t1"


@pytest.mark.parametrize("arguments", [{}, {"text": 12}, {"text": "ok", "unexpected": 1}])
def test_bad_arguments_do_not_execute(tmp_path, arguments):
    runner, journal = make_runner(tmp_path)
    result = execute_registered_tool(runner, "text_length", arguments)
    assert result["isError"]
    assert journal.list_all()[0].status.value == "denied"


@pytest.mark.parametrize("mode", ["auto", "log", "ask_console"])
def test_approval_denial_and_timeout(tmp_path, mode):
    runner, journal = make_runner(tmp_path, entry={**ENTRY, "approval": "required"})
    runner.cfg.approval.mode = mode
    runner.cfg.approval.default_allow = False
    runner.cfg.approval.timeout = 0.01
    assert execute_registered_tool(runner, "text_length", {"text": "abc"})["isError"]
    assert journal.list_all()[0].status.value == "denied"
    assert not runner.broker.pending_ids


def test_approval_allows_execution(tmp_path):
    runner, journal = make_runner(tmp_path, entry={**ENTRY, "approval": "required"})
    runner.cfg.approval.mode = "auto"
    runner.cfg.approval.default_allow = True
    assert not execute_registered_tool(runner, "text_length", {"text": "abc"})["isError"]


def test_missing_handler_fails_at_setup():
    cfg = Config()
    cfg.tools.entries = [{**ENTRY, "handler": "tasker.registered_tools:does_not_exist"}]
    with pytest.raises(AttributeError):
        ToolCatalog.from_config(cfg)


def test_unknown_tool_cannot_call_native_runtime(tmp_path):
    runner, journal = make_runner(tmp_path)
    assert execute_registered_tool(runner, "run_command", {"command": "echo test"})["isError"]
    assert not journal.list_all()


def test_handler_failure_is_recorded(tmp_path):
    runner, journal = make_runner(tmp_path)
    runner.tool_runtime.local_adapter._handlers["text_length"] = lambda *_: 1 / 0
    assert execute_registered_tool(runner, "text_length", {"text": "abc"})["isError"]
    assert journal.list_all()[0].status.value == "failed"


def test_codex_wire_request_and_response(tmp_path):
    runner, journal = make_runner(tmp_path)
    assert runner._registered_tool_params()["dynamicTools"][0]["inputSchema"] == ENTRY["input_schema"]
    responses = []
    runner._respond = lambda rid, **kwargs: responses.append((rid, kwargs))
    runner._handle_server_request({"id": 10, "method": "item/tool/call", "params": {
        "tool": "text_length", "arguments": {"text": "abc"}, "callId": "c1",
    }})
    assert responses[0][0] == 10
    assert responses[0][1]["result"]["success"]
    assert json.loads(responses[0][1]["result"]["contentItems"][0]["text"]) == {"length": 3}
    assert journal.list_all()[0].result.success


def test_sdk_mcp_server_exposes_tool(tmp_path):
    runner, journal = make_runner(tmp_path, "claude")
    options = runner._build_options()
    assert options.mcp_servers["taskdispatcher"]["type"] == "sdk"


def test_mcp_protocol_discovery_call_and_error(tmp_path):
    import anyio
    from mcp import ClientSession

    runner, journal = make_runner(tmp_path, "claude")
    server = runner._build_options().mcp_servers["taskdispatcher"]["instance"]

    async def exercise():
        client_send, server_receive = anyio.create_memory_object_stream(10)
        server_send, client_receive = anyio.create_memory_object_stream(10)
        async with anyio.create_task_group() as group:
            group.start_soon(server.run, server_receive, server_send, server.create_initialization_options())
            async with ClientSession(client_receive, client_send) as client:
                await client.initialize()
                listing = await client.list_tools()
                assert [tool.name for tool in listing.tools] == ["text_length"]
                result = await client.call_tool("text_length", {"text": "你好abc"})
                assert not result.is_error
                assert json.loads(result.content[0].text) == {"length": 5}
                invalid = await client.call_tool("text_length", {"text": 42})
                assert invalid.is_error
                runner.cfg.approval.mode = "log"
                # A runtime failure must remain an MCP tool error, not a successful text response.
                runner.tool_runtime.local_adapter._handlers["text_length"] = lambda *_: 1 / 0
                failed = await client.call_tool("text_length", {"text": "abc"})
                assert failed.is_error
            group.cancel_scope.cancel()

    anyio.run(exercise)
    assert sorted(r.status.value for r in journal.list_all()) == ["failed", "success"]


def test_task_permissions_filter_discovery_and_invocation(tmp_path):
    runner, journal = make_runner(tmp_path, entry={**ENTRY, "access": "write"})
    runner.run.task.workspace_access = "read_only"
    assert not exposed_tools(runner)
    assert execute_registered_tool(runner, "text_length", {"text": "abc"})["isError"]
    assert not journal.list_all()


def test_sdk_backend_notifications_do_not_duplicate_local_journal(tmp_path):
    from tasker.sdk_runner import sdk
    runner, journal = make_runner(tmp_path, "claude")
    runner._handle_block(sdk.ToolUseBlock(id="wire1", name="mcp__taskdispatcher__text_length",
                                         input={"text": "abc"}))
    execute_registered_tool(runner, "text_length", {"text": "abc"})
    runner._handle_block(sdk.ToolResultBlock(tool_use_id="wire1", content="done", is_error=False))
    record, = journal.list_all()
    assert record.result.success


@pytest.mark.parametrize("changes", [
    {"execution_mode": "unsupported"},
    {"name": "bad name"},
    {"handler": "missing_separator"},
    {"handler": "tasker.registered_tools:__doc__"},
    {"handler": "asyncio:sleep"},
    {"input_schema": {"type": "string"}},
])
def test_invalid_registration_fails_before_execution(changes):
    cfg = Config()
    cfg.tools.entries = [{**ENTRY, **changes}]
    with pytest.raises(ValueError):
        ToolCatalog.from_config(cfg)


def test_metadata_only_entry_does_not_require_handler():
    from tasker.registered_tools import configured_tools

    cfg = Config()
    cfg.tools.entries = [{"name": "metadata_only", "description": "just a hint"}]
    assert list(configured_tools(cfg)) == []
    assert "metadata_only" in {item.name for item in ToolCatalog.from_config(cfg).descriptors}


@pytest.mark.parametrize("approved", [True, False])
def test_console_immediate_response_is_not_lost(tmp_path, approved):
    runner, journal = make_runner(tmp_path, entry={**ENTRY, "approval": "required"})
    runner.cfg.approval.mode = "ask_console"
    original_emit = runner._emit

    def respond_immediately(event):
        if event.kind == "permission_request":
            assert runner.broker.resolve(event.data["id"], allowed=approved)
        original_emit(event)

    runner._emit = respond_immediately
    result = execute_registered_tool(runner, "text_length", {"text": "abc"})
    assert result["isError"] is not approved
    assert not runner.broker.pending_ids
    assert journal.list_all()[0].result.success is approved


@pytest.mark.parametrize("entry", [
    {**ENTRY, "executors": ["claude"]},
    {**ENTRY, "workdir_scopes": ["repository"]},
])
def test_executor_and_workdir_filter_discovery(tmp_path, entry):
    runner, _ = make_runner(tmp_path, entry=entry)
    assert not exposed_tools(runner)


def test_catalog_deny_filters_discovery(tmp_path):
    runner, _ = make_runner(tmp_path, "claude")
    runner.cfg.claude.disallowed_tools = ["text_length"]
    runner.tool_catalog = ToolCatalog.from_config(runner.cfg)
    assert not exposed_tools(runner)


def test_missing_runtime_or_adapter_hides_tools(tmp_path):
    runner, _ = make_runner(tmp_path)
    runner.tool_runtime.local_adapter = None
    assert not exposed_tools(runner)
    runner.tool_runtime = None
    assert not exposed_tools(runner)


def test_non_object_arguments_are_rejected(tmp_path):
    runner, journal = make_runner(tmp_path)
    assert execute_registered_tool(runner, "text_length", ["abc"])["isError"]
    assert not journal.list_all()


@pytest.mark.parametrize("has_tools", [True, False])
def test_codex_handshake_advertises_tools_only_when_available(tmp_path, has_tools):
    runner, _ = make_runner(tmp_path)
    if not has_tools:
        runner.tool_runtime = None
    messages = []
    replies = iter([
        {"result": {}},
        {"result": {"thread": {"id": "thread1"}}},
        {"result": {"turn": {"id": "turn1"}}},
    ])
    runner._write = messages.append
    runner._await_response = lambda *args, **kwargs: next(replies)
    runner._handshake(None)
    assert ("capabilities" in messages[0]["params"]) is has_tools
    assert ("dynamicTools" in messages[2]["params"]) is has_tools
    assert runner._thread_id == "thread1"


def test_codex_unexpected_bridge_error_returns_failure(tmp_path, monkeypatch):
    import tasker.registered_tools as bridge

    runner, _ = make_runner(tmp_path)
    responses = []
    runner._respond = lambda rid, **kwargs: responses.append(kwargs["result"])

    def fail(*args):
        raise RuntimeError("internal failure")

    monkeypatch.setattr(bridge, "execute_registered_tool", fail)
    runner._handle_server_request({"id": 1, "method": "item/tool/call", "params": {}})
    assert responses[0]["success"] is False
    assert "RuntimeError" in responses[0]["contentItems"][0]["text"]


def test_sdk_without_runtime_preserves_native_options(tmp_path):
    runner, _ = make_runner(tmp_path, "claude")
    runner.tool_runtime = None
    assert not runner._registered_sdk_tools()
    assert not runner._build_options().mcp_servers


def test_sdk_multiple_tools_keep_their_own_names(tmp_path):
    from dataclasses import replace

    runner, _ = make_runner(tmp_path, "claude")
    first = exposed_tools(runner)[0]
    second = replace(first, name="constant")
    runner.tool_runtime.registry.register(second)
    runner.tool_runtime.local_adapter.register("constant", lambda *_: {"value": 99})
    runner.tool_catalog = None
    tools = runner._registered_sdk_tools()
    results = [asyncio.run(tool.handler({"text": "abc"})) for tool in tools]
    assert json.loads(results[0]["content"][0]["text"]) == {"length": 3}
    assert json.loads(results[1]["content"][0]["text"]) == {"value": 99}
    assert all(result["is_error"] is False for result in results)
