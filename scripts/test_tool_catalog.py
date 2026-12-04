from tasker.tool_catalog import (
    ToolCatalog,
    ToolDescriptor,
)

catalog = ToolCatalog()

# 1. 注册工具
catalog.register(
    ToolDescriptor(
        name="code_search",
        description="搜索代码仓库",
        executors=frozenset({"claude"}),
        access="read_only",
        workdir_scopes=frozenset({"repository"}),
    )
)

# 2. 搜索工具
tools = catalog.search(
    "code_search",
    executor="claude",
    workspace_access="read_only",
    workdir_scope="repository",
)

print(tools)

# 3. 校验工具是否允许使用
decision = catalog.decision(
    "code_search",
    executor="claude",
    workspace_access="read_only",
    workdir_scope="repository",
)

print(decision.allowed)
print(decision.reason)

