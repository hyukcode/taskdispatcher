"""将配置中的本地工具绑定到 Runtime，并为两个执行器提供统一调用入口。"""
from __future__ import annotations

import importlib
import inspect
import re
import threading
from typing import TYPE_CHECKING, Any, Iterator
from uuid import uuid4

from .domain.tool import (
    ApprovalRequirement,
    ToolAccess,
    ToolExecutionMode,
    ToolIdempotency,
    ToolSideEffect,
    ToolSpec,
)
from .domain.tool_call import ToolInvocation
from .models import Event
from .tool_adapter import LocalHandler, LocalToolAdapter
from .tool_policy import ToolPolicyContext

if TYPE_CHECKING:
    from .config import Config
    from .runner_base import RunnerBase
    from .tool_registry import ToolRegistry


def _load_handler(name: str, target: str) -> LocalHandler:
    """启动阶段解析可信模块；不支持异步函数，避免把协程对象当成执行结果。"""
    module, separator, attribute = target.partition(":")
    if not separator or not module or not attribute:
        raise ValueError(f"tool {name}: handler must be module:function")
    handler = getattr(importlib.import_module(module), attribute)
    if not callable(handler) or inspect.iscoroutinefunction(handler):
        raise ValueError(f"tool {name}: handler must be a synchronous callable")
    return handler


def configured_tools(cfg: Config) -> Iterator[tuple[ToolSpec, LocalHandler]]:
    """旧配置只提供元数据；声明为本地工具的条目必须有 schema 和实现。"""
    for entry in cfg.tools.entries:
        mode = entry.get("execution_mode", "backend_native")
        if mode == "backend_native":
            continue
        if mode != "tasker_local":
            raise ValueError(
                "configured executable tools currently require execution_mode=tasker_local"
            )
        name = entry.get("name", "")
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]{0,63}", name):
            raise ValueError(f"invalid executable tool name: {name}")
        handler = _load_handler(name, entry.get("handler", ""))
        schema = entry.get("input_schema")
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise ValueError(f"tool {name}: input_schema must describe an object")
        spec = ToolSpec(
            name=name,
            description=entry.get("description", ""),
            executors=frozenset(entry.get("executors", ["claude", "codex"])),
            workdir_scopes=frozenset(entry.get("workdir_scopes", ["session", "repository"])),
            access=ToolAccess(entry.get("access", "write")),
            side_effect=ToolSideEffect(entry.get("side_effect", "unknown")),
            idempotency=ToolIdempotency(entry.get("idempotency", "unknown")),
            approval=ApprovalRequirement(entry.get("approval", "required")),
            execution_mode=ToolExecutionMode.TASKER_LOCAL,
            input_schema=schema,
            source="config",
        )
        yield spec, handler


def bind_configured_tools(cfg: Config, registry: ToolRegistry) -> LocalToolAdapter:
    """同一个名称同时绑定能力定义和处理函数。"""
    adapter = LocalToolAdapter()
    for spec, handler in configured_tools(cfg):
        registry.register(spec)
        adapter.register(spec.name, handler)
    return adapter


def exposed_tools(runner: RunnerBase) -> tuple[ToolSpec, ...]:
    """只发布当前执行器、工作目录和访问权限允许的本地工具。"""
    runtime = runner.tool_runtime
    if runtime is None or runtime.local_adapter is None:
        return ()
    task = runner.run.task
    available = []
    for spec in runtime.registry.specs:
        if spec.execution_mode != ToolExecutionMode.TASKER_LOCAL:
            continue
        if runner.source not in spec.executors:
            continue
        if task.workdir_scope not in spec.workdir_scopes:
            continue
        if task.workspace_access == "read_only" and spec.access == ToolAccess.WRITE:
            continue
        if runner.tool_catalog is not None and not runner.tool_decision(spec.name).allowed:
            continue
        available.append(spec)
    return tuple(available)


def _text_response(text: str, *, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def _wait_for_approval(runner: RunnerBase, request: Event) -> bool:
    """先注册再发布事件，防止用户立即回应时丢失审批结果。"""
    call_id = request.data["id"]
    ready = threading.Event()
    approved = False

    def resolve(allowed: bool, feedback: str) -> None:
        nonlocal approved
        approved = allowed
        ready.set()

    runner.broker.register_async(
        call_id,
        kind="permission",
        run=runner.run,
        event=request,
        resolver=resolve,
    )
    try:
        runner._emit(request)
        answered = ready.wait(runner.cfg.approval.timeout)
        return answered and approved
    finally:
        runner.broker.unregister(call_id)


def _request_approval(
    runner: RunnerBase, call_id: str, name: str, arguments: dict[str, Any]
) -> bool:
    mode = runner.cfg.approval.mode
    request = Event(
        kind="permission_request",
        source=runner.source,
        text=f"执行本地工具 {name}",
        data={"id": call_id, "tool": name, "input": arguments, "auto": mode == "auto"},
    )
    if mode == "ask_console":
        approved = _wait_for_approval(runner, request)
    else:
        runner._emit(request)
        approved = mode == "auto" and runner.cfg.approval.default_allow
    runner._emit(Event(
        kind="permission_result",
        source=runner.source,
        text=f"本地工具审批: {approved}",
        data={"id": call_id, "allowed": approved},
    ))
    return approved


def execute_registered_tool(
    runner: RunnerBase, name: str, arguments: Any
) -> dict[str, Any]:
    """校验调用入口，交给 Runtime 审批和执行，再返回统一结果。"""
    if name not in {spec.name for spec in exposed_tools(runner)}:
        return _text_response("Tool unavailable for this task", is_error=True)
    if not isinstance(arguments, dict):
        return _text_response("Tool arguments must be an object", is_error=True)

    # exposed_tools 已确认 Runtime 存在；原生工具不会进入这里。
    runtime = runner.tool_runtime
    call_id = uuid4().hex
    context = ToolPolicyContext(
        executor=runner.source,
        task_id=runner.run.task.id,
        attempt_id=runner.run.attempt_id,
        tool_name=name,
        input_data=arguments,
        workspace_access=runner.run.task.workspace_access,
        workdir_scope=runner.run.task.workdir_scope,
        workdir=runner.workdir,
    )
    prepared = runtime.prepare(context, external_call_id=call_id)
    approved = False
    if prepared.decision.requires_approval:
        approved = _request_approval(runner, call_id, name, arguments)
    result = runtime.execute(prepared, approval_granted=approved)
    runner._emit(Event(
        kind="interaction",
        source=runner.source,
        text=f"本地工具 {name}: {result.status.value}",
        data={"invocation_id": result.invocation_id, "tool": name},
    ))
    return _text_response(result.output or result.error, is_error=not result.success)


def text_length(arguments: dict[str, Any], invocation: ToolInvocation) -> dict[str, int]:
    """示例纯函数：统计 Unicode 码点数，不访问文件或网络。"""
    return {"length": len(arguments["text"])}
