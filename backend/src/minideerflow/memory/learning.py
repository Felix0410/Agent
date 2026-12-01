"""反馈验证、经验抽取和人工审核发布共用现有工具边界。"""

import asyncio
import logging
import re
from uuid import uuid4

from pydantic import ValidationError

from minideerflow.memory.experience import (
    LEARN,
    LEARNABLE,
    WRITES,
    ExperienceCandidate,
    workflow_text,
)
from minideerflow.memory.lesson import (
    EXTRACT_LESSON,
    FailureLessonCandidate,
    eligible_feedback,
    lesson_evidence,
    validate_lesson,
)
from minideerflow.memory.lesson_repository import LessonRepository
from minideerflow.memory.models import MemoryError, MemoryOperation, digest
from minideerflow.memory.service import MERGE
from minideerflow.personal.service import PERSONAL_TOOLS
from minideerflow.skills.learned import render_skill
from minideerflow.skills.models import SkillError

logger = logging.getLogger("minideerflow")


class LearningService:
    def __init__(self, repository, memory, workspace, catalog, store):
        self.repository = repository
        self.lessons = LessonRepository(repository.database)
        self.memory = memory
        self.workspace = workspace
        self.catalog = catalog
        self.store = store
        self.worker = None
        self._lock = asyncio.Lock()

    @property
    def enabled(self):
        return (
            self.store is not None
            and self.memory.settings.memory_enabled
            and self.memory.settings.experience_learning_enabled
        )

    @property
    def lessons_enabled(self):
        return (
            self.memory.settings.memory_enabled and self.memory.settings.experience_learning_enabled
        )

    async def feedback(self, run, entry):
        """只有服务端实际终态可接受反馈，启用后唤醒学习 worker。"""
        if run.status not in {"SUCCEEDED", "FAILED", "CANCELLED"}:
            raise MemoryError("RUN_NOT_TERMINAL", "Run is still active", 409)
        personal = any(trace.name in PERSONAL_TOOLS for trace in run.tool_calls)
        async with self._lock:
            # 与 recall 使用同一把锁，撤回和 SQL 快照不能交错读取旧来源。
            async with self.memory._writes:
                result, revoked = await self.repository.put_feedback(
                    run, entry, self.enabled and not personal, self.lessons_enabled and not personal
                )
                for memory_id in revoked:
                    await self.memory.purge_vector(memory_id)
            if self.worker and (self.enabled or self.lessons_enabled):
                self.worker.wake()
        return result

    async def _verified_tools(self, run):
        if (
            run.status != "SUCCEEDED"
            or run.error_code
            or any(not trace.ok or trace.name in PERSONAL_TOOLS for trace in run.tool_calls)
        ):
            return [], []
        tools = list(
            dict.fromkeys(
                trace.name
                for trace in run.tool_calls
                if trace.name in LEARNABLE and trace.name in self.catalog.registry.names
            )
        )
        if not tools or tools == ["list_files"]:
            return [], []
        facts = []
        # 写操作以当前登记过的真实文件及 SHA 检查作为结果证明。
        if WRITES.intersection(tools):
            artifacts = await self.workspace.list_artifacts(run.thread_id)
            owned = [item for item in artifacts if item.run_id == run.id]
            if not owned:
                return [], []
            for artifact in owned:
                await self.workspace.download_artifact(run.thread_id, artifact.artifact_id)
            facts.append("Registered output artifact content and hash verified")
        for trace in run.tool_calls:
            if trace.name == "read_text":
                await self.workspace.repository.get_file_for_thread(
                    run.thread_id, trace.args.get("file_id", "")
                )
        if {"search_knowledge", "search_web", "fetch_webpage", "list_evidence"}.intersection(tools):
            documents, web = await self.repository.verified_evidence(run.id, run.thread_id)
            if "search_knowledge" in tools and not documents:
                return [], []
            if {"search_web", "fetch_webpage", "list_evidence"}.intersection(tools) and not web:
                return [], []
            facts.append("Current-run evidence exists and is registered")
        if tools:
            facts.append("Runtime recorded successful tool results in the listed order")
        return tools, facts

    async def process(self, run_id, revision):
        """只把真实成功工具名、验证类型及安全反馈发送给抽取模型。"""
        if not self.enabled:
            return False
        run = await self.memory.runs.get_run(run_id)
        feedback = await self.repository.feedback(run_id)
        if (
            not feedback
            or feedback["revision"] != revision
            or not feedback["confirmed"]
            or feedback["rating"] != "POSITIVE"
        ):
            return False
        tools, facts = await self._verified_tools(run)
        if not tools:
            return False
        if "write_text" in tools or "read_text" in tools:
            task_type = "file processing"
        elif "calculate" in tools:
            task_type = "calculation"
        else:
            task_type = "information retrieval"
        uses = await self.repository.used_versions(run.id)
        prior = next(
            (
                use
                for use in uses
                if use["active_version_id"] == use["skill_version_id"]
                and use["status"] == "APPROVED"
            ),
            None,
        )
        result = await self.memory.extractor.request(
            LEARN,
            {
                "task_type": task_type,
                "verified_tool_order": tools,
                "verification": facts,
                "user_feedback": feedback["comment"],
                "revision_for_prior_skill": bool(prior),
            },
        )
        try:
            draft = ExperienceCandidate.model_validate(result)
        except ValidationError:
            raise MemoryError("INVALID_EXPERIENCE", "Invalid experience draft", 422) from None
        if not set(draft.required_tools) <= set(tools):
            raise MemoryError("INVALID_EXPERIENCE_TOOLS", "Workflow tools are not verified", 422)
        slug = (
            re.sub(r"[^a-z0-9]+", "-", draft.title.lower()).strip("-")[:23].rstrip("-")
            or "workflow"
        )
        name = prior["name"] if prior else f"learn-{slug}-{digest(task_type, draft.title)[:6]}"
        target = prior["skill_version_id"] if prior else None
        equivalent = await self._equivalent(
            workflow_text(draft), digest("experience", task_type, name), "EXPERIENCE"
        )
        async with self._lock:
            current = await self.repository.skill(name)
            if not target and current:
                target = current["active_version_id"]
            memory_id = await self.repository.create_candidate(
                run, revision, draft, task_type, name, target, equivalent
            )
        if memory_id:
            async with self.memory._writes:
                await self.memory._index_entry(memory_id)
        return bool(memory_id)

    async def _equivalent(self, source, slot, kind):
        if self.memory.index is None:
            return None
        try:
            entries = await self.memory.repository.active_entries()
            eligible = {
                f"{e['id']}:{e['revision']}": e
                for e in entries
                if e["slot_key"] == slot and e["kind"] == kind
            }
            if not eligible:
                return None
            profile, hits = await self.memory._neighbors(source)
            for key, _ in hits:
                row = eligible.get(key)
                if row and row["index_profile"] == profile:
                    if row["content"] == source:
                        return row["id"], row["revision"]
                    existing = {
                        field: row[field]
                        for field in ("id", "revision", "content", "scope_key", "attribute")
                    }
                    decision = MemoryOperation.model_validate(
                        await self.memory.extractor.request(
                            MERGE, {"existing": existing, "candidate": source}
                        )
                    )
                    if (decision.action, decision.target_id, decision.expected_revision) == (
                        "MERGE",
                        row["id"],
                        row["revision"],
                    ):
                        return row["id"], row["revision"]
        except Exception:  # noqa: BLE001 - 比对失败时保留可人工核对的独立经验。
            logger.warning("Experience reconciliation unavailable")
        return None

    async def process_lesson(self, run_id, revision):
        """复用无工具 JSON 提取，只发送用户反馈和有界稳定错误类别。"""
        if not self.lessons_enabled:
            return False
        run = await self.memory.runs.get_run(run_id)
        feedback = await self.repository.feedback(run_id)
        if (
            not feedback
            or feedback["revision"] != revision
            or feedback["rating"] != "NEGATIVE"
            or not eligible_feedback(run, feedback["comment"])
        ):
            return False
        if any(trace.name in PERSONAL_TOOLS for trace in run.tool_calls):
            return False
        task_type, scope, evidence, order = lesson_evidence(run)
        result = await self.memory.extractor.request(
            EXTRACT_LESSON,
            {
                "task_type": task_type,
                "scope": scope,
                "evidence": evidence,
                "tool_order": order[:10],
                "user_feedback": feedback["comment"],
            },
        )
        try:
            draft = FailureLessonCandidate.model_validate(result)
        except ValidationError:
            raise MemoryError("INVALID_LESSON", "Invalid lesson draft", 422) from None
        return await self.lessons.save_candidate(run, revision, draft)

    async def approve_lesson(self, candidate_id):
        """审核人批准后才写当前记忆版本及 Chroma；相同域的教训可合并来源。"""
        if not self.lessons_enabled:
            raise MemoryError("MEMORY_DISABLED", "Failure lesson learning is disabled", 409)
        candidate = await self.lessons.pending(candidate_id)
        run = await self.memory.runs.get_run(candidate["run_id"])
        draft = FailureLessonCandidate.model_validate_json(candidate["draft"])
        feedback = await self.repository.feedback(run.id)
        if not feedback or feedback["revision"] != candidate["feedback_revision"]:
            raise MemoryError("STALE_LESSON_CANDIDATE", "Lesson source is unavailable", 409)
        draft = validate_lesson(draft, run, feedback["comment"])
        equivalent = await self._equivalent(draft.content, draft.slot, "LESSON")
        async with self._lock, self.memory._writes:
            memory_id = await self.lessons.publish(candidate_id, run, draft, equivalent)
            await self.memory._index_entry(memory_id)
        return memory_id

    async def approve(self, candidate_id):
        """重查来源、工具、文件内容和 CAS 后发布。"""
        if not self.enabled:
            raise MemoryError("MEMORY_DISABLED", "Experience learning is disabled", 409)
        async with self._lock:
            candidate = await self.repository.pending(candidate_id)
            try:
                draft = ExperienceCandidate.model_validate_json(candidate["draft"])
                run = await self.memory.runs.get_run(candidate["run_id"])
                tools, _ = await self._verified_tools(run)
                if (
                    not set(draft.required_tools) <= set(tools)
                    or candidate["name"] in self.catalog._entries
                ):
                    raise SkillError("SKILL_NOT_ALLOWED")
                raw, meta = render_skill(candidate["name"], draft)
                version = str(uuid4())
                sha = self.store.write(version, meta.name, raw)
                try:
                    return await self.repository.publish(candidate_id, version, meta, sha)
                except BaseException:
                    self.store.remove(version, meta.name)
                    raise
            except (SkillError, OSError, ValueError):
                raise MemoryError(
                    "SKILL_PUBLISH_FAILED", "Skill could not be published safely", 409
                ) from None

    def _allowed(self, meta, policy):
        tools = set(meta.allowed_tools)
        registry = self.catalog.registry
        return (
            tools <= LEARNABLE
            and tools <= registry.names
            and tools <= policy.allowed_names
            and all(registry.get(name).permission in policy.allowed_permissions for name in tools)
        )

    async def available(self, policy):
        """只展示仍获批准且当前策略可用的版本。"""
        if not self.enabled:
            return []
        result = []
        for version in await self.repository.published():
            try:
                meta, _ = self.store.read(version)
                if meta.name not in self.catalog._entries and self._allowed(meta, policy):
                    result.append(
                        {
                            "name": meta.name,
                            "description": meta.description,
                            "required_tools": meta.allowed_tools,
                            "availability": "available",
                            "version": version["id"],
                        }
                    )
            except (SkillError, OSError, ValueError):
                continue
        return result

    async def read(self, name, policy):
        """调用时再次验证 active、SHA 和真实 Run，再登记加载的版本。"""
        if not self.enabled:
            raise SkillError("SKILL_NOT_ALLOWED")
        async with self._lock:
            versions = await self.repository.published(name)
            if len(versions) != 1:
                raise SkillError("SKILL_NOT_ALLOWED")
            version = versions[0]
            meta, body = self.store.read(version)
            if not self._allowed(meta, policy) or not await self.repository.record_use(
                name, version["id"], policy.run_id, policy.thread_id
            ):
                raise SkillError("SKILL_NOT_ALLOWED")
            return body

    async def rollback(self, name, version_id, expected):
        if not self.enabled:
            raise MemoryError("MEMORY_DISABLED", "Experience learning is disabled", 409)
        async with self._lock:
            version = await self.repository.version(name, version_id)
            try:
                meta, _ = self.store.read(version) if version else (None, None)
                if not meta or not set(meta.allowed_tools) <= self.catalog.registry.names:
                    raise SkillError("SKILL_NOT_ALLOWED")
            except (SkillError, OSError, TypeError, ValueError):
                raise MemoryError(
                    "SKILL_VERSION_CONFLICT", "Skill version cannot be activated", 409
                ) from None
            await self.repository.rollback(name, version_id, expected)

    async def disable(self, name):
        async with self._lock:
            await self.repository.disable(name)

    async def redact(self, *, name):
        async with self._lock:
            self.remove_files(await self.repository.redact(name=name))

    def remove_files(self, versions):
        if self.store is None:
            return
        for version in versions:
            try:
                self.store.remove(version["id"], version["name"])
            except (SkillError, OSError, ValueError):
                logger.warning("Revoked skill cleanup unavailable")
