import asyncio
from io import BytesIO

from starlette.datastructures import UploadFile

from minideerflow.knowledge.repository import KnowledgeRepository
from minideerflow.runtime.db import RuntimeDatabase
from minideerflow.runtime.repository import RuntimeRepository
from minideerflow.workspace.repository import WorkspaceRepository
from minideerflow.workspace.service import WorkspaceService
from minideerflow.workspace.storage import WorkspaceStorage


def test_restart_marks_staging_failed(tmp_path):
    async def check():
        db_path = tmp_path / "knowledge.sqlite"
        database = await RuntimeDatabase.open(db_path)
        storage = WorkspaceStorage(tmp_path / "files")
        storage.open()
        try:
            await database.init_schema()
            thread = await RuntimeRepository(database).create_thread()
            workspace = WorkspaceService(WorkspaceRepository(database), storage)
            file = await workspace.upload(thread.id, UploadFile(BytesIO(b"data"), filename="a.txt"))
            await KnowledgeRepository(database).start_version(file)
        finally:
            storage.close()
            await database.close()
        database = await RuntimeDatabase.open(db_path)
        try:
            await database.init_schema()
            repository = KnowledgeRepository(database)
            await repository.reconcile_orphans()
            record = (await repository.list_documents(thread.id))[0]
            assert record.latest.status == "FAILED"
            assert record.latest.error_code == "INTERRUPTED"
            assert record.active_version_id is None
        finally:
            await database.close()

    asyncio.run(check())
