"""协调显式启用的持久记忆与当前业务 Run。"""

from minideerflow.memory.models import suppressed_statement


class MemoryService:
    def __init__(self, repository, runs, extractor, settings):
        self.repository = repository
        self.runs = runs
        self.extractor = extractor
        self.settings = settings

    async def process_run(self, run_id: str) -> bool:
        """只提取已成功 Run 中用户本轮的原话。"""
        run = await self.runs.get_run(run_id)
        if run.status != "SUCCEEDED" or suppressed_statement(run.input_message):
            return False
        candidates = await self.extractor.extract(run.input_message)
        changed = False
        for candidate in candidates:
            applied = await self.repository.apply(run, candidate)
            changed = bool(applied) or changed
        return changed

    def status(self):
        """公开设置与本阶段能力，避免泄露地址和凭据。"""
        return {
            "enabled": self.settings.memory_enabled,
            "experience_enabled": False,
            "recall": "unavailable",
            "chat_model": self.settings.model_name,
        }
