"""SQLite FTS5 派生索引，仅从已发布版本的 SQL 原文构建。"""

import re
import sqlite3
from dataclasses import dataclass

from minideerflow.knowledge.fusion import reciprocal_rank_fusion

_TABLES = {"unicode61": "knowledge_fts_words", "trigram": "knowledge_fts_trigrams"}
_CJK = re.compile(r"[\u3400-\u9fff]+")
_WORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9._=+\-/]*|[\u3400-\u9fff]+")
_STOP = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "for",
        "how",
        "in",
        "is",
        "of",
        "or",
        "the",
        "to",
        "was",
        "what",
        "when",
        "where",
        "which",
        "who",
        "with",
    ]
)
_ACTIVE_CHUNKS = """FROM knowledge_chunks c JOIN knowledge_documents d
    ON d.id=c.document_id AND d.active_version_id=c.version_id
    JOIN knowledge_index_versions v ON v.id=c.version_id AND v.document_id=d.id AND v.status='READY'"""


@dataclass(frozen=True)
class LexicalHit:
    chunk_id: str
    score: float | None
    method: str


def _terms(query: str, keywords: list[str]) -> tuple[list[str], list[str], list[str]]:
    words, trigrams, short = [], [], []
    # 只取字面词；标点标识符保留给 trigram，绝不把 MATCH 语法交给调用方。
    for token in _WORDS.findall(" ".join([*keywords, query])):
        token = token.strip("._=+-/")
        if not token or token.lower() in _STOP:
            continue
        if _CJK.fullmatch(token):
            if len(token) < 3:
                short.append(token)
            else:
                trigrams.append(token[:36])
        elif not token.isalnum() and len(token) >= 3:
            trigrams.append(token[:80])
            words.extend(word for word in re.findall("[A-Za-z0-9]+", token) if len(word) >= 2)
        else:
            words.append(token[:80])
    return tuple(list(dict.fromkeys(items))[:20] for items in (words, trigrams, short))


def _match(terms: list[str]) -> str:
    return " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)


class LexicalIndex:
    def __init__(self, database):
        self.database = database
        self.tables: dict[str, str] = {}
        self.state = "unavailable"
        self.has_data = False

    async def initialize(self):
        """显式探测两个 tokenizer；缺少 FTS5 时仍保留 dense 路径。"""
        for tokenizer, table in _TABLES.items():
            try:
                async with self.database.transaction() as conn:
                    await conn.execute(f"""CREATE VIRTUAL TABLE IF NOT EXISTS {table} USING fts5(
                        source_text,section,chunk_id UNINDEXED,version_id UNINDEXED, tokenize='{tokenizer}')""")
            except sqlite3.Error:
                continue
            self.tables[tokenizer] = table
        if self.tables:
            async with self.database.transaction() as conn:
                await conn.execute("""CREATE TABLE IF NOT EXISTS knowledge_fts_versions (
                    version_id TEXT PRIMARY KEY REFERENCES knowledge_index_versions(id),
                    schema_key TEXT NOT NULL
                )""")
            self.state = "dirty" if await self.pending() else "ready"
            async with self.database.transaction() as conn:
                self.has_data = bool(
                    await conn.execute_fetchall(
                        "SELECT 1 FROM knowledge_documents WHERE active_version_id IS NOT NULL LIMIT 1"
                    )
                )

    @property
    def schema_key(self):
        return "v1:" + ",".join(self.tables)

    async def pending(self):
        if not self.tables:
            return []
        async with self.database.transaction() as conn:
            rows = await conn.execute_fetchall(
                """SELECT v.id FROM knowledge_documents d
                JOIN knowledge_index_versions v ON v.id=d.active_version_id AND v.status='READY'
                LEFT JOIN knowledge_fts_versions f ON f.version_id=v.id AND f.schema_key=?
                WHERE f.version_id IS NULL ORDER BY v.id""",
                (self.schema_key,),
            )
        return [row["id"] for row in rows]

    async def remove(self, conn, version_id):
        if not self.tables or not version_id:
            return
        for table in self.tables.values():
            await conn.execute(f"DELETE FROM {table} WHERE version_id=?", (version_id,))
        await conn.execute("DELETE FROM knowledge_fts_versions WHERE version_id=?", (version_id,))

    async def populate(self, conn, version_id, old_version=None):
        """在发布事务内写入并核验词法索引；失败只回滚派生数据。"""
        if not self.tables:
            return False
        await conn.execute("SAVEPOINT lexical_version")
        try:
            await self.remove(conn, old_version)
            await self.remove(conn, version_id)
            expected = (
                await conn.execute_fetchall(
                    "SELECT chunk_count FROM knowledge_index_versions WHERE id=? AND status='READY'",
                    (version_id,),
                )
            )[0][0]
            for table in self.tables.values():
                await conn.execute(
                    f"""INSERT INTO {table}(source_text,section,chunk_id,version_id)
                    SELECT source_text,section,id,version_id FROM knowledge_chunks WHERE version_id=?""",
                    (version_id,),
                )
                count = (
                    await conn.execute_fetchall(
                        f"SELECT count(*) FROM {table} WHERE version_id=?", (version_id,)
                    )
                )[0][0]
                if count != expected:
                    raise sqlite3.IntegrityError("FTS chunk count mismatch")
            await conn.execute(
                "INSERT INTO knowledge_fts_versions VALUES(?,?)", (version_id, self.schema_key)
            )
        except sqlite3.Error:
            await conn.execute("ROLLBACK TO lexical_version")
            self.state = "dirty"
            return False
        finally:
            await conn.execute("RELEASE lexical_version")
        self.has_data = True
        return True

    async def search(self, version_ids, query, keywords, limit):
        """授权版本先于排序与 LIMIT；返回索引 ID，不从 FTS 读取原文。"""
        if not version_ids or not self.tables:
            return [], False
        words, trigrams, short = _terms(query, keywords)
        scope = ",".join("?" for _ in version_ids)
        branches = []
        async with self.database.transaction() as conn:
            indexed = await conn.execute_fetchall(
                f"""SELECT version_id FROM knowledge_fts_versions
                WHERE schema_key=? AND version_id IN ({scope})""",
                (self.schema_key, *version_ids),
            )
            ready = [row["version_id"] for row in indexed]
            complete = len(ready) == len(version_ids) and len(self.tables) == len(_TABLES)
            if not ready:
                return [], False
            active = ",".join("?" for _ in ready)
            for key, terms in (("unicode61", words), ("trigram", trigrams)):
                table = self.tables.get(key)
                if not table or not terms:
                    continue
                rows = await conn.execute_fetchall(
                    f"""SELECT c.id,bm25({table}) AS score
                    {_ACTIVE_CHUNKS} JOIN {table} ON {table}.chunk_id=c.id AND {table}.version_id=c.version_id
                    WHERE c.version_id IN ({active}) AND {table} MATCH ?
                    ORDER BY score,c.id LIMIT ?""",
                    (*ready, _match(terms), limit),
                )
                branches.append([LexicalHit(row["id"], row["score"], key) for row in rows])
            if short:
                condition = " OR ".join(
                    "instr(COALESCE(c.section,'') || ' ' || c.source_text,?)>0" for _ in short
                )
                rows = await conn.execute_fetchall(
                    f"""SELECT c.id {_ACTIVE_CHUNKS}
                    WHERE c.version_id IN ({active}) AND ({condition}) ORDER BY c.id LIMIT ?""",
                    (*ready, *short, limit),
                )
                branches.append([LexicalHit(row["id"], None, "exact_substring") for row in rows])
        merged = []
        for branch in branches:
            by_id = {hit.chunk_id: hit for hit in [*branch, *merged]}
            merged = [
                by_id[key]
                for key, _ in reciprocal_rank_fusion(
                    [row.chunk_id for row in merged], [row.chunk_id for row in branch], limit=limit
                )
            ]
        return merged, complete
