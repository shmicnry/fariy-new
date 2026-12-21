"""Shared on-disk contract. Standard library only, including during installation."""

import json
import os
from pathlib import Path
import stat

SPACES = ("life", "work", "research")
WORKSPACE_SECRETS = frozenset({"credentials", "credentials.json", "api-token", "web-password.json"})
MEDIA = {"书房": "library", "文档": "documents", "音乐": "music", "视频": "videos"}
VIEWS = {
    "设置": "settings",
    "个人档案": "profile",
    "兴趣": "interests",
    "经历": "experiences",
    "技能": "skills",
    "知识": "knowledge",
    "学习成果": "learning",
    "求助": "requests",
}
INTERNAL = ("database", "files", "state")
TOP = (
    "identity",
    "memory",
    "workspace",
    "models",
    "integrations",
    "backups",
    "transfers",
    "resources",
    *VIEWS.values(),
)
MANIFEST = {
    "format": "fairy-home",
    "version": 12,
    "storage": {name: "storage/" + name for name in INTERNAL},
    "views": VIEWS,
    "resources": MEDIA,
    "spaces": list(SPACES),
}
GUIDE = """# Fairy 的家 · V12

请保留 manifest.json、.fairy-storage 和系统目录名。可在各资源空间内使用中文文件名。
通过管理台「Fairy 的家」管理资料。仅复制此文件夹不能恢复正在运行的数据库。

## 文件放在哪里

- resources/library 放书籍，resources/documents 放文档，resources/music 放音乐，resources/videos 放视频。
- 各类下的 life、work、research 分别对应生活、工作、研究。文件须放进空间，例如 resources/documents/work/计划.pdf。
- 文件被发现后仍需按授权收录。不要移到其他空间来更改权限。移动或改名可能影响原进度。
- 适合阅读的格式包括 TXT、MD、PDF、DOCX。EPUB、RTF 可由本机应用打开。

## 哪些由服务管理

- identity 保存人设、形象和音色原件。models 为本地模型，integrations 存本机集成配置。
- profile、memory、interests、settings、experiences、skills、learning、requests 分别展示档案、记忆、兴趣、设置、经历、技能、学习成果和求助。
- knowledge 下的 life、work、research 分别展示个人知识。课程等公共摘要位于上一层。
- current.json 会自动更新，手工修改会被覆盖。完整状态以数据库及原始文件为准。
- storage 下的 database、state、files 为数据库、运行状态和文件中心。transfers 用于传输，workspace 为工作区。
- workspace/evolution 按类别保存成长记录、测试、补丁和启用历史。文件仅供查阅，换机恢复后需重新验证并启用。
- workspace/evolution/outlook/current.json 展示 Fairy 从生活经历和公开见闻形成的想法、依据与下一步。
- backups 下的数据库备份不包含全部文件。请通过 scripts/fairy_home.py export 做跨机导出，并单独保管校验摘要。
  导出包含私人资料且未加密，换机后另行设置本机登录、密钥和外部服务。不要共享整个目录。
"""


def media_parts(folder, space):
    if space not in SPACES or folder not in MEDIA:
        raise ValueError("invalid_media_location")
    return ("resources", MEDIA[folder], space)


def is_v12(root: Path) -> bool:
    """Never interpret unverified manifest values as path components."""
    manifest = root / "manifest.json"
    if root.is_symlink():
        raise ValueError("unsafe_data_root")
    if not os.path.lexists(manifest):
        if os.path.lexists(root / "storage"):
            raise ValueError("missing_storage_manifest")
        return False
    info = manifest.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
        raise ValueError("unsafe_storage_manifest")
    with os.fdopen(os.open(manifest, os.O_RDONLY | os.O_NOFOLLOW), "rb") as src:
        if json.loads(src.read(16385)) != MANIFEST:
            raise ValueError("unsupported_storage_manifest")
    if any(os.path.lexists(root / name) for name in INTERNAL):
        raise ValueError("ambiguous_storage_layout")
    for path in (root / "storage", *(root / "storage" / name for name in INTERNAL)):
        if path.is_symlink() or not path.is_dir():
            raise ValueError("invalid_storage_directory")
    return True


def area(root: Path, name: str) -> Path:
    if name not in (*INTERNAL, *TOP):
        raise ValueError("invalid_storage_area")
    return root / "storage" / name if name in INTERNAL and is_v12(root) else root / name


def state_dir() -> Path:
    if value := os.getenv("FAIRY_STATE_DIR"):
        return Path(value)
    data = os.getenv("FAIRY_DATA_ROOT")
    if data and is_v12(Path(data)):
        return Path(data) / "storage/state"
    return Path("var")


def files_dir(state=None) -> Path:
    if override := os.getenv("FAIRY_FILES_ROOT"):
        return Path(override).absolute()
    if data := os.getenv("FAIRY_DATA_ROOT"):
        return area(Path(data), "files").absolute()
    return (Path(state or state_dir()) / "files").absolute()


def create_v12(root: Path) -> None:
    """Initialize an empty private staging folder, never merge into a user tree."""
    root.mkdir(mode=0o700, exist_ok=True)
    if root.is_symlink() or any(root.iterdir()):
        raise FileExistsError("storage_target_not_empty")
    folders = [*TOP, "storage", *MANIFEST["storage"].values()]
    for name in folders:
        (root / name).mkdir(mode=0o700)
    for space in SPACES:
        (root / "knowledge" / space).mkdir(mode=0o700)
        for folder in MEDIA:
            parent = root / "resources" / MEDIA[folder]
            parent.mkdir(mode=0o700, exist_ok=True)
            (parent / space).mkdir(mode=0o700)
    for name, content in (
        ("README.md", GUIDE),
        ("manifest.json", json.dumps(MANIFEST, ensure_ascii=False, indent=2, sort_keys=True) + "\n"),
    ):
        with (root / name).open("x", encoding="utf-8") as out:
            os.fchmod(out.fileno(), 0o600)
            out.write(content)
