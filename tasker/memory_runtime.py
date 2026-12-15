from __future__ import annotations

import hashlib
import re
import time

from dataclasses import replace

from .context import fair
from .artifact_store import (
    ArtifactStore,
)

from .domain.artifact import (
    ArtifactKind,
)

from .domain.memory import (
    MemoryKind,
    MemoryRecord,
    MemoryScope,
    MemoryStatus,
    new_memory_record,
)

from .memory_store import (
    MemoryStore,
)

from .models import (
    SubTask,
    TaskRun,
)


class MemoryManager:

    def __init__(
        self,
        store: MemoryStore,
        *,
        session_id: str,

        artifact_store:
            ArtifactStore | None = None,

        session_limit: int = 8,
        long_term_limit: int = 4,

        task_result_max_chars: int = 4000,

        artifact_threshold_chars: int = 3000,
        artifact_preview_chars: int = 800,

        context_max_chars: int = 6000,

        long_term_enabled: bool = False,
    ) -> None:

        self.store = store

        self.session_id = session_id

        self.artifact_store = (
            artifact_store
        )

        self.session_limit = max(
            0,
            session_limit,
        )

        self.long_term_limit = max(
            0,
            long_term_limit,
        )

        self.task_result_max_chars = max(
            200,
            task_result_max_chars,
        )

        self.artifact_threshold_chars = max(
            500,
            artifact_threshold_chars,
        )

        self.artifact_preview_chars = max(
            100,
            artifact_preview_chars,
        )

        self.context_max_chars = max(
            500,
            context_max_chars,
        )

        self.long_term_enabled = (
            long_term_enabled
        )

    # =========================
    # identity
    # =========================

    @staticmethod
    def _stable_id(
        *,
        scope: MemoryScope,
        session_id: str,
        kind: MemoryKind,
        key: str,
    ) -> str:

        raw = (
            f"{scope.value}|"
            f"{session_id}|"
            f"{kind.value}|"
            f"{key}"
        )

        digest = hashlib.sha256(
            raw.encode("utf-8")
        ).hexdigest()[:24]

        return f"m-{digest}"

    # =========================
    # write
    # =========================

    def remember_session(
        self,
        *,
        kind: MemoryKind,
        content: str,
        key: str,
        source_task_id: str = "",
        tags: tuple[str, ...] | None = None,
        artifact_ids: tuple[str, ...] | None = None,
        priority: int = 50,
    ) -> MemoryRecord:

        content = content.strip()
        if not content:
            raise ValueError(
                "memory content is empty"
            )

        if not key.strip():
            raise ValueError(
                "memory key is empty"
            )

        memory_id = self._stable_id(
            scope=MemoryScope.SESSION,
            session_id=self.session_id,
            kind=kind,
            key=key,
        )

        existing = self.store.load(
            scope=MemoryScope.SESSION,
            session_id=self.session_id,
            memory_id=memory_id,
        )

        if existing is None:
            record = new_memory_record(
                memory_id=memory_id,
                scope=MemoryScope.SESSION,
                kind=kind,
                content=content,
                session_id=self.session_id,
                source_task_id=source_task_id,
                key=key,
                tags=tags if tags is not None else (),
                artifact_ids=artifact_ids if artifact_ids is not None else (),
                priority=priority,
            )

        else:

            record = replace(
                existing,
                status=(
                    MemoryStatus.ACTIVE
                ),
                content=content,
                source_task_id=(
                    source_task_id
                    or existing.source_task_id
                ),
                tags=(
                    existing.tags if tags is None else tags
                ),
                artifact_ids=(
                    existing.artifact_ids if artifact_ids is None else artifact_ids
                ),
                priority=max(
                    0,
                    min(
                        100,
                        priority,
                    ),
                ),
                superseded_by="",
                updated_at=time.time(),
            )

        return self.store.save(
            record
        )

    def remember_fact(
        self,
        *,
        key: str,
        content: str,
        priority: int = 80,
    ) -> MemoryRecord:

        return self.remember_session(
            kind=MemoryKind.FACT,
            key=key,
            content=content,
            tags=("fact",),
            priority=priority,
        )

    def remember_decision(
        self,
        *,
        key: str,
        content: str,
        priority: int = 90,
    ) -> MemoryRecord:

        return self.remember_session(
            kind=MemoryKind.DECISION,
            key=key,
            content=content,
            tags=("decision",),
            priority=priority,
        )

    # =========================
    # TaskRun -> Memory
    # =========================

    def record_task_run(
        self,
        run: TaskRun,
    ) -> MemoryRecord | None:

        if run.status != "success":
            return None

        output = (
            run.output
            or ""
        ).strip()

        if not output:
            return None

        artifact_ids: tuple[
            str, ...
        ] = ()

        if (
            self.artifact_store is not None
            and len(output)
            > self.artifact_threshold_chars
        ):

            artifact = (
                self.artifact_store
                .save_text(
                    task_id=run.task.id,

                    name=(
                        f"{run.task.id}-"
                        "output.txt"
                    ),

                    content=output,

                    kind=(
                        ArtifactKind
                        .TASK_OUTPUT
                    ),
                )
            )

            artifact_ids = (
                artifact.id,
            )

            preview = (run.output_summary or output)[
                :self.artifact_preview_chars
            ]

            content = (
                f"任务 {run.task.id} "
                f"({run.task.title}) "
                "执行成功。\n"
                "完整输出已保存为 Artifact。\n"
                f"artifact_id={artifact.id}\n"
                f"path={artifact.relative_path}\n"
                f"size={artifact.size_bytes}\n"
                "\n输出预览：\n"
                f"{preview}"
            )

        else:

            preview = (run.output_summary or output)[
                :self.task_result_max_chars
            ]

            content = (
                f"任务 {run.task.id} "
                f"({run.task.title}) "
                "执行成功。\n"
                f"{preview}"
            )

        return self.remember_session(
            kind=MemoryKind.TASK_RESULT,

            key=(
                f"task-result:"
                f"{run.task.id}"
            ),

            content=content,

            source_task_id=(
                run.task.id
            ),

            tags=(
                "task-result",
                run.task.id,
                run.task.executor,
            ),

            artifact_ids=artifact_ids,

            priority=70,
        )

    # =========================
    # promotion
    # =========================

    def promote(
        self,
        record: MemoryRecord,
        *,
        key: str,
        priority: int | None = None,
    ) -> MemoryRecord:

        if (
            record.scope
            != MemoryScope.SESSION
        ):
            raise ValueError(
                "only session memory "
                "can be promoted"
            )

        # Session Artifact 的生命周期
        # 不能直接跨 Session。
        if record.artifact_ids:
            raise ValueError(
                "memory referencing session "
                "artifacts cannot be promoted"
            )

        memory_id = self._stable_id(
            scope=MemoryScope.LONG_TERM,
            session_id="",
            kind=record.kind,
            key=key,
        )

        existing = self.store.load(
            scope=MemoryScope.LONG_TERM,
            memory_id=memory_id,
        )

        now = time.time()

        if existing is None:

            promoted = new_memory_record(
                memory_id=memory_id,

                scope=(
                    MemoryScope.LONG_TERM
                ),

                kind=record.kind,

                content=record.content,

                key=key,

                tags=record.tags,

                priority=(
                    record.priority
                    if priority is None
                    else priority
                ),
            )

        else:

            promoted = replace(
                existing,

                status=(
                    MemoryStatus.ACTIVE
                ),

                content=record.content,

                tags=record.tags,

                priority=(
                    existing.priority
                    if priority is None
                    else max(
                        0,
                        min(
                            100,
                            priority,
                        ),
                    )
                ),

                superseded_by="",

                updated_at=now,
            )

        return self.store.save(
            promoted
        )

    # =========================
    # retrieval
    # =========================

    @staticmethod
    def _terms(
        text: str,
    ) -> set[str]:

        return {
            token.casefold()
            for token
            in re.findall(
                r"[A-Za-z0-9_./-]+|"
                r"[\u4e00-\u9fff]{2,}",
                text,
            )
            if token.strip()
        }

    def _score(
        self,
        record: MemoryRecord,
        query: str,
    ) -> tuple[
        int,
        int,
        float,
    ]:

        terms = self._terms(
            query
        )

        haystack = (
            record.content
            + " "
            + " ".join(
                record.tags
            )
            + " "
            + record.key
        ).casefold()

        matches = sum(
            1
            for term in terms
            if term in haystack
        )

        return (
            matches,
            record.priority,
            record.updated_at,
        )

    def _relevant(
        self,
        records: list[
            MemoryRecord
        ],
        *,
        query: str,
        limit: int,
    ) -> list[MemoryRecord]:

        if limit <= 0:
            return []

        scored = [
            (
                self._score(
                    record,
                    query,
                ),
                record,
            )
            for record in records
            if record.status
            == MemoryStatus.ACTIVE
        ]

        # 如果有 query，0 命中的 Memory 不注入。
        if self._terms(query):

            scored = [
                item
                for item in scored
                if item[0][0] > 0
            ]

        scored.sort(
            key=lambda item:
                item[0],
            reverse=True,
        )

        return [
            record
            for _score, record
            in scored[:limit]
        ]

    # =========================
    # Direct dependency
    # =========================

    def _task_result_memory(
        self,
        task_id: str,
    ) -> MemoryRecord | None:

        memory_id = self._stable_id(
            scope=MemoryScope.SESSION,

            session_id=self.session_id,

            kind=MemoryKind.TASK_RESULT,

            key=(
                f"task-result:"
                f"{task_id}"
            ),
        )

        return self.store.load(
            scope=MemoryScope.SESSION,
            session_id=self.session_id,
            memory_id=memory_id,
        )

    # =========================
    # Working Memory
    # =========================

    def build_working_memory(self, *, node: SubTask, dependency_runs: list[TaskRun], session_state: dict) -> str:
        sections = self.working_sections(node=node, dependency_runs=dependency_runs, session_state=session_state)
        return self.render_working_memory(sections, self.context_max_chars)

    def working_sections(
        self,
        *,
        node: SubTask,

        dependency_runs:
            list[TaskRun],

        session_state: dict,
    ) -> tuple[list[str], list[str]]:

        sections: list[str] = []

        dependency_task_ids = {
            run.task.id
            for run
            in dependency_runs
        }

        # ---------------------
        # 1. Direct dependency
        # ---------------------

        for run in dependency_runs:

            if run.status != "success":
                continue

            remembered = (
                self._task_result_memory(
                    run.task.id
                )
            )

            if (
                remembered is not None
                and remembered.status
                == MemoryStatus.ACTIVE
            ):
                sections.append(
                    "[直接依赖]\n"
                    + remembered.content
                )

                continue

            # 兼容旧 Session。
            output = (
                run.output
                or ""
            ).strip()

            if not output:
                continue

            preview = (run.output_summary or output)[
                :self.artifact_preview_chars
            ]

            if len(output) > len(preview):

                preview += (
                    "\n...[旧任务输出已截断]..."
                )

            sections.append(
                "[直接依赖]\n"
                f"{run.task.id} "
                f"{run.task.title}\n"
                f"{preview}"
            )

        dependencies, sections = sections, []

        # ---------------------
        # 2. Runtime feedback
        # ---------------------

        feedback = str(
            session_state.get(
                "feedback",
                "",
            )
            or ""
        ).strip()

        if feedback:
            sections.append(
                "[上一轮反馈]\n"
                + feedback
            )

        query = " ".join(
            (
                node.title,
                node.description,
                node.acceptance,
                node.tool,
                node.context,
            )
        )

        # ---------------------
        # 3. Session Memory
        # ---------------------

        session_records = (
            self.store.list_session(
                self.session_id
            )
        )

        # Direct dependency
        # 已经注入，避免重复。
        session_records = [
            record
            for record
            in session_records
            if not (
                record.kind
                == MemoryKind.TASK_RESULT
                and record.source_task_id
                in dependency_task_ids
            )
        ]

        relevant_session = (
            self._relevant(
                session_records,

                query=query,

                limit=(
                    self.session_limit
                ),
            )
        )

        for record in relevant_session:

            sections.append(
                "[Session Memory "
                f"{record.kind.value}]\n"
                f"{record.content}"
            )

        # ---------------------
        # 4. Long-term Memory
        # ---------------------

        if self.long_term_enabled:

            long_term_records = (
                self.store
                .list_long_term()
            )

            relevant_long_term = (
                self._relevant(
                    long_term_records,

                    query=query,

                    limit=(
                        self.long_term_limit
                    ),
                )
            )

            for record in (
                relevant_long_term
            ):

                sections.append(
                    "[Long-term Memory "
                    f"{record.kind.value}]\n"
                    f"{record.content}"
                )

        return dependencies, sections

    def render_working_memory(self, sections, budget: int) -> str:
        dependencies, records = sections
        limit = min(self.context_max_chars, budget)
        direct = fair(dependencies, limit)
        return self._render_budgeted(([direct] if direct else []) + records, limit)

    # =========================
    # Context Budget
    # =========================

    def _render_budgeted(
        self,
        sections: list[str],
        remaining: int,
    ) -> str:

        if not sections:
            return ""


        rendered: list[str] = []

        for section in sections:

            separator_cost = (
                2
                if rendered
                else 0
            )

            available = (
                remaining
                - separator_cost
            )

            if available <= 0:
                break

            if len(section) <= available:

                rendered.append(
                    section
                )

                remaining -= (
                    len(section)
                    + separator_cost
                )

                continue

            if available >= 80:

                suffix = (
                    "\n...[Memory 截断]..."
                )

                head_size = max(
                    0,
                    available
                    - len(suffix)
                )

                rendered.append(
                    section[:head_size]
                    + suffix
                )

            break

        return "\n\n".join(
            rendered
        )