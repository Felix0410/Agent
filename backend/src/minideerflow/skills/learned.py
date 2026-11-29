"""使用现有 SkillCatalog 解析由审核发布的不可变 SKILL.md。"""

import hashlib
import os
import re
from pathlib import Path
from uuid import UUID

import yaml

from minideerflow.skills.loader import MAX_FILE, SkillCatalog, _root_fd
from minideerflow.skills.models import SkillError, SkillMeta


def render_skill(name, draft):
    """服务端生成 frontmatter，模型只提供已验证的结构化字段。"""
    header = SkillMeta(name=name, description=draft.title, allowed_tools=draft.required_tools)
    front = yaml.safe_dump(header.model_dump(), allow_unicode=True, sort_keys=False)
    steps = "\n".join(f"{number}. {line}" for number, line in enumerate(draft.steps, 1))
    body = (
        f"适用条件\n{draft.when_to_use}\n\n步骤\n{steps}\n\n结果核验\n{draft.verification}"
        f"\n\n失败处理\n{draft.avoid}\n"
        "\n仅使用本轮输入和工具实际结果。写操作必须获得当前用户授权并经 ToolGuard 许可。\n"
    )
    raw = f"---\n{front}---\n{body}".encode()
    if len(raw) > MAX_FILE:
        raise SkillError("SKILL_TOO_LARGE")
    meta, _ = SkillCatalog._parse(raw)
    return raw, meta


class LearnedSkillStore:
    def __init__(self, root: Path, registry):
        self.root = root
        self.registry = registry

    def _parts(self, version, name):
        if str(UUID(version)) != version or not re.fullmatch(r"learn-[a-z0-9-]{1,34}", name):
            raise SkillError("SKILL_UNSAFE_PATH")
        return self.root / version

    def write(self, version, name, raw):
        """fd 锚定父目录，只允许同一小目录内原子发布。"""
        path = self._parts(version, name)
        with _root_fd(self.root.parent) as parent:
            try:
                os.mkdir(self.root.name, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        with _root_fd(self.root) as rootfd:
            os.mkdir(version, 0o700, dir_fd=rootfd)
        try:
            with _root_fd(path) as versionfd:
                os.mkdir(name, 0o700, dir_fd=versionfd)
            with _root_fd(path / name) as skillfd:
                fd = os.open(
                    ".pending",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=skillfd,
                )
                with os.fdopen(fd, "wb") as out:
                    out.write(raw)
                    out.flush()
                    os.fsync(out.fileno())
                os.replace(".pending", "SKILL.md", src_dir_fd=skillfd, dst_dir_fd=skillfd)
            sha = hashlib.sha256(raw).hexdigest()
            self.read({"id": version, "name": name, "sha256": sha})
            return sha
        except BaseException:
            self.remove(version, name)
            raise

    def read(self, version):
        """复用安全读取、大小和 YAML 解析，核对已批准内容的摘要。"""
        name = version["name"]
        path = self._parts(version["id"], name)
        # 这里读的目录完全来自 SQL 版本，不扫描数据/孤儿目录。
        catalog = SkillCatalog(self.registry, path)
        entry = catalog._entries.get(name)
        if entry is None or entry.digest != version["sha256"]:
            raise SkillError("SKILL_CHANGED")
        raw, _ = catalog._read(entry.directory, entry)
        meta, body = catalog._parse(raw)
        return meta, body

    def remove(self, version, name):
        """只清理本次 staging 或 SQL 已撤销的确切文件。"""
        path = self._parts(version, name)
        try:
            with _root_fd(path / name) as skillfd:
                for filename in (".pending", "SKILL.md"):
                    try:
                        os.unlink(filename, dir_fd=skillfd)
                    except FileNotFoundError:
                        continue
            with _root_fd(path) as versionfd:
                os.rmdir(name, dir_fd=versionfd)
        except FileNotFoundError:
            pass
        with _root_fd(self.root) as rootfd:
            try:
                os.rmdir(version, dir_fd=rootfd)
            except FileNotFoundError:
                pass
