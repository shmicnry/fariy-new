"""Private, disposable views of eligible owner records alongside owner-managed media."""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import stat
from contextlib import contextmanager
from itertools import islice, zip_longest
from pathlib import Path
from uuid import uuid4

from sqlalchemy import select, text, union_all

from . import storage_layout as layout
from .home_spaces import FOLDERS
from .mac_file_shares import walk
from .persona import read_persona
from .service import Service
from .store import Record

MEDIA = {"书房": "read", "文档": "read", "音乐": "music", "视频": "video"}
_RESOURCE_PATHS = {
    layout.media_parts(folder, space): (folder, space)
    for folder in MEDIA
    for space in layout.SPACES
}
_VIEW_PATHS = (
    *((name,) for name in layout.VIEWS.values()),
    ("memory",),
    *((layout.VIEWS["知识"], space) for space in layout.SPACES),
)
EXTENSIONS = {
    "read": {".txt", ".md", ".pdf", ".epub", ".rtf", ".docx"},
    "music": {".mp3", ".wav", ".flac", ".m4a", ".aac", ".aiff", ".ogg"},
    "video": {".mp4", ".mov", ".mkv", ".m4v", ".webm"},
}
# Select fields explicitly. In particular never serialize credentials, device tokens,
# HTTP endpoints, paths, raw desktop observations, conversations or pending proposals.
VIEWS = {
    "config": (
        "设置",
        "通用",
        (
            "daily_minutes pet_enabled pet_skin mac_execute mac_file_write "
            "mac_installed_apps mac_allowed_apps autonomy_enabled autonomy_daily_minutes autonomy_daily_items "
            "autonomy_topic_enabled autonomy_topics source_refresh_enabled source_refresh_interval_hours"
        ),
    ),
    "model_config": (
        "设置",
        "模型",
        (
            "ollama_model cloud_enabled cloud_model memory_mode smart_task_routing "
            "local_context_window local_max_output_tokens cloud_context cloud_daily_request_limit"
        ),
    ),
    "initiative_preferences": (
        "设置",
        "主动联系",
        "enabled reflection_enabled share_experiences contact_mode quiet_mode quiet_start quiet_end daily_limit weekly_limit",
    ),
    "home_preferences": (
        "设置",
        "日常生活",
        (
            "enabled activities temperament interval_minutes daily_limit "
            "desktop_enabled autonomous auto_learn local_choice interests"
        ),
    ),
    "skill_package": ("技能", "工具", "name version purpose permissions installed enabled quarantined"),
    "acquired_skill": ("技能", "习得技能", "title summary executable"),
    "material": ("知识", "资料", "title source_type"),
    "world_claim": ("知识", "有出处的主张", "subject predicate value quote verification"),
    "home_space": ("设置", "知识空间", "space goal tools chat_search"),
    "home_gap_policy": ("设置", "知识缺口研读", "space enabled"),
    "home_study": ("设置", "研读方向", "space topic enabled collect last_at"),
    "home_recall": ("学习成果", "回忆练习", "space attempts correct streak due"),
    "home_life_goal": ("经历", "生活目标", "space activity target_days"),
    "home_goal_decision": ("设置", "生活目标建议暂停至", "activity until"),
    "home_knowledge": ("知识", "本地学习", "space title source_type version text"),
    "home_learning": ("学习成果", "自主研读", "space title summary verified checks"),
    "home_recipe": ("技能", "已验证方法", "space title method checks uses"),
    "home_task": ("经历", "任务回执", "space kind activity checkpoint attempts"),
    "course": ("学习成果", "课程", "title stage mastered read_chunks total_chunks notes notes_method"),
    "practice": ("学习成果", "练习", "evaluation score feedback"),
    "goal": ("学习成果", "学习目标", "title summary verification"),
    "evolution_lesson": ("学习成果", "实验心得", "lesson"),
    "memory": ("个人档案", "已确认记忆", "subject category text"),
    "home_activity": (
        "经历",
        "日常活动",
        "activity action reason summary verification finished_at autonomous decided_by wish lesson",
    ),
    "home_interest": ("兴趣", "日常兴趣", "activity score reason"),
    "home_media_preference": ("兴趣", "文件偏好", "source score"),
    "home_help": ("求助", "需要帮助", "activity code message"),
    "home_request": ("求助", "待确认事项", "activity code message expires_at"),
}
CATEGORIES = tuple(dict.fromkeys(category for category, _, _ in VIEWS.values()))
MAX_RECORDS = 100
SENSITIVE = re.compile(
    r"密码|密钥|口令|验证码|私钥|凭证|令牌|身份证|银行卡|别记|不要记|保密|秘密|"
    r"password|passwd|secret|credential|authorization|bearer\s|token\b|api.?key|"
    r"\bsk-[a-z0-9_-]{6,}|-----BEGIN|://\S+[@?#]|/(?:Users|Volumes|private)/",
    re.IGNORECASE,
)
GUIDE = """Fairy 的家 · 使用说明

「书房」「文档」可放 TXT、Markdown（.md）、PDF、DOCX，上传上限为 8 MiB。
EPUB 和 RTF 可交给 Mac 阅读应用打开，内置阅读器暂不支持提取这两种格式。
「音乐」支持 MP3、WAV、M4A、AAC、AIFF、FLAC 和 Ogg。
「视频」支持 MP4、MOV、M4V、MKV 和 WebM。
音视频单个文件可上传至 128 MiB。本机分析限 64 MiB 和 5 分钟，长文件请分段。
各分类下的「工作空间」「研究空间」子目录独立管理，其余归生活空间。
可手动导入。自主学习默认只分析生活空间允许的资料。其他空间须单独启用研读方向。
研读方向和生活目标可在「Fairy 的家」管理。练习记录不含作答原文。
可按主题创建最多三级子文件夹。自动发现会跳过隐藏文件和链接。

「设置」「个人档案」「技能」「知识」「学习成果」「经历」「兴趣」「求助」会自动更新。
「求助」仅提供请求摘要。实际状态、确认和授权撤销请在手机或网页的「求助与授权」中操作。
各目录的「当前记录.json」按类型列出最近 100 条可展示记录，长文仅显示摘要。
经历中的作品编号仅代表打开过公开页面。阅读进度按字符计，播放进度按秒计。
文件偏好使用相对路径的摘要作为编号，1 表示优先，-1 表示仅手动选择。
请通过 Fairy 修改或撤回记录。手动改动自动生成的文件会在同步时被覆盖。

这些资料仅供本人使用，请勿共享目录。完整历史和原始设置保存在 PostgreSQL。
同机迁移请使用 Fairy 安装器重新选择数据目录。跨机可用 scripts/fairy_home.py export
导出包含数据库和文件的独立备份。备份未加密，请自行保管，并单独保存校验摘要。
请不要直接复制运行中的数据库。换机后需重新设置登录密码和本机密钥。
"""


def _write(directory, name, content):
    """Publish a complete private file without crossing links or rewriting unchanged data."""
    data = content.encode("utf-8")
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return _publish(directory, name, data)
    with os.fdopen(fd, "rb") as current:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("home_file_not_private")
        old = current.read(len(data) + 1)
        if stat.S_IMODE(info.st_mode) == 0o600 and old == data:
            return
        # The first two lines identify the generated guide or JSON document.
        if old.split(b"\n", 2)[:2] != data.split(b"\n", 2)[:2]:
            raise OSError("home_file_conflict")
    _publish(directory, name, data, replace=True)


@contextmanager
def _staged(directory, data):
    """Flush an undiscoverable file and keep its inode pinned until publication ends."""
    temporary = f".fairy-{uuid4().hex}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
            yield temporary, os.fstat(fd)
    finally:
        try:
            os.unlink(temporary, dir_fd=directory)
        except FileNotFoundError:
            pass


def _publish(directory, name, data, *, replace=False):
    with _staged(directory, data) as (temporary, _):
        if replace:
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
        else:
            os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)


def _display(value):
    if isinstance(value, str):
        # Scan the displayed excerpt plus a margin for a credential crossing its boundary.
        return (
            None
            if SENSITIVE.search(value[:2100])
            else value[:2000] + ("…" if len(value) > 2000 else "")
        )
    if isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        return [
            item
            for item in value[:32]
            if isinstance(item, str) and len(item) <= 200 and not SENSITIVE.search(item)
        ]
    return None


def _view_rows(session):
    """One indexed page per type and a bounded batch for each dependency level."""
    pages = []
    for kind in VIEWS:
        statuses = (
            ("active", "completed") if kind in ("home_activity", "goal", "home_task") else ("active",)
        )
        pages.append(
            select(Record)
            .where(
                Record.scope == "owner",
                Record.kind == kind,
                Record.status.in_(statuses),
            )
            .order_by(Record.created_at.desc(), Record.id.desc())
            .limit(MAX_RECORDS)
        )
    rows = session.scalars(select(Record).from_statement(union_all(*pages))).all()
    rows.sort(key=lambda r: (r.created_at, r.id), reverse=True)
    known = {row.id: row for row in rows}
    pending = rows
    for _ in range(5):
        missing = set()
        for row in pending:
            if row.kind in ("turn", "history_claim") or '"source_ids"' not in row.payload:
                continue
            refs = json.loads(row.payload).get("source_ids")
            if isinstance(refs, list) and len(refs) <= 32:
                missing.update(ref for ref in refs if isinstance(ref, str) and ref not in known)
        if not missing or len(known) + len(missing) > 4096:
            break  # Unresolved references make the derived record ineligible.
        pending = session.scalars(
            select(Record).where(
                Record.scope == "owner",
                Record.id.in_(missing),
                Record.status.in_(("active", "completed")),
            )
        ).all()
        known.update((row.id, row) for row in pending)
    return rows, known


def _views(db):
    from .home_library import coverage_hint, limited_media

    output = {category: [] for category in CATEGORIES}
    profile = read_persona()
    if profile:
        output["个人档案"].append(
            {"类别": "已确认人设", **{k: _display(v) for k, v in profile.items()}}
        )
    service = Service(db)
    with db.sessions() as session:
        session.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        policies = session.scalars(
            select(Record).where(
                Record.scope == "owner",
                Record.kind == "memory_policy",
                Record.status == "active",
            )
        )
        blocked = {
            rid for policy in policies for rid in json.loads(policy.payload)["suppressed_source_ids"]
        }
        rows, known = _view_rows(session)
        checked = {}
        question_kinds = set()
        if any(row.kind == "home_learning" and '"self_question"' in row.payload for row in rows):
            from . import home, home_learning, home_spaces

            prefs, host = home.preferences(session)
            tools = home_spaces.policy(session, "life")["tools"]
            if (prefs.enabled and host == home.machine_id()
                    and home_learning._questions_enabled(prefs, tools)):
                question_kinds = set(prefs.activities)

        def visible(rid, depth=0):
            if not isinstance(rid, str) or depth > 5 or rid in blocked:
                return False
            if rid in checked:
                return checked[rid]
            checked[rid] = False  # cycles fail closed
            row = known.get(rid)
            if (
                not row
                or not service.source_eligible(row)
                or not service.turn_source_visible(session, row)
            ):
                return False
            if row.kind not in ("turn", "history_claim"):
                data = json.loads(row.payload)
                refs = data.get("source_ids", [])
                if row.kind == "memory" and (data.get("reviewed") is not True or not refs):
                    return False
                if (
                    not isinstance(refs, list)
                    or len(refs) > 32
                    or not all(visible(ref, depth + 1) for ref in refs)
                ):
                    return False
            checked[rid] = True
            return True

        for row in rows:
            if not visible(row.id):
                continue
            category, label, fields = VIEWS[row.kind]
            values = json.loads(row.payload)
            if row.kind in ("home_help", "home_request") and (
                values.get("decision") == "rejected" or values.get("snoozed_until") or values.get("expires_at")
            ):
                from .home_requests import pending

                if not pending(session, row):
                    continue
            entry = {
                key: _display(values[key]) for key in fields.split() if values.get(key) is not None
            }
            if row.kind in ("home_knowledge", "home_learning", "home_recipe"):
                original = values
                if row.kind != "home_knowledge":
                    # Use the same live source already loaded for withdrawal checks.
                    refs = values.get("source_ids")
                    if not refs or known[refs[0]].kind != "home_knowledge":
                        continue
                    original = json.loads(known[refs[0]].payload)
                    if original.get("space", "life") != values.get("space", "life"):
                        continue
                kind, partial = original.get("source_type"), original.get("partial")
                if row.kind == "home_learning" and kind in question_kinds:
                    entry.update(home_learning.question_fields(original, values))
                if hint := coverage_hint(kind, partial):
                    entry["识别范围"] = hint
                    if limited_media(kind, partial):
                        if row.kind == "home_recipe":
                            continue
                        if row.kind == "home_learning":
                            entry["verified"] = False
            interests = values.get("interests")
            if row.kind == "home_activity":
                ids = values.get("post_ids")
                if isinstance(ids, list) and values.get("activity") == "douyin":
                    entry["作品编号"] = [
                        x for x in ids[:5] if isinstance(x, str) and re.fullmatch(r"[0-9]{1,32}", x)
                    ]
                media = values.get("media")
                if isinstance(media, dict) and media.get("state") in ("reading", "progress"):
                    entry["阅读进度" if media["state"] == "reading" else "播放进度"] = {
                        k: media[k] for k in ("start", "end", "total")
                        if type(media.get(k)) in (int, float) and 0 <= media[k] < 1e10
                    }
            if row.kind == "home_media_preference" and not re.fullmatch(
                "[0-9a-f]{64}", str(entry.get("source", ""))
            ):
                continue
            if row.kind == "home_preferences" and isinstance(interests, dict):
                entry["interests"] = {
                    key: score
                    for key, score in interests.items()
                    if key in ("read", "music", "video", "study", "douyin", "game", "desktop")
                    and isinstance(score, int)
                }
            if not entry or None in entry.values():
                continue
            if row.kind == "memory" and values.get("category") in ("preference", "practice_feedback"):
                category = "兴趣" if values["category"] == "preference" else "经历"
            output[category].append(
                {
                    "类别": label,
                    "时间": row.created_at,
                    "状态": row.status,
                    "编号": row.id,
                    "版本": row.revision,
                    **entry,
                }
            )
    return output


def _projection_files(views, v12):
    if not v12:
        return {(folder,): entries for folder, entries in views.items()}

    # Always write empty projections, too. After a withdrawal a previous file
    # must not outlive the last visible record in its category or space.
    files = {path: [] for path in _VIEW_PATHS}
    for folder, entries in views.items():
        for entry in entries:
            path = (layout.VIEWS[folder],)
            if entry["类别"] == VIEWS["home_knowledge"][1]:
                space = entry.get("space", "life")
                if space not in layout.SPACES:
                    continue
                path += (space,)
            elif folder == "个人档案" and entry["类别"] == VIEWS["memory"][1]:
                path = ("memory",)
            files[path].append(entry)
    return files


def _ensure_path(directory, parts):
    if not parts:
        return
    try:
        os.mkdir(parts[0], 0o700, dir_fd=directory)
    except FileExistsError:
        pass
    with walk(directory, parts[:1]) as child:
        _ensure_path(child, parts[1:])


def _legacy_shelf(folder, space):
    return (folder,) if space == "life" else (folder, FOLDERS[space])


def _media_kind(parts, *, v12=False):
    if v12:
        shelf = _RESOURCE_PATHS.get(parts[:3])
        if not shelf or len(parts) < 4:
            return None
        folder, space = shelf
        # These names at the top of life would collide with the historical
        # identifier of a different space. Never issue such an identifier.
        if space == "life" and parts[3] in FOLDERS.values():
            return None
        parts = (folder, *parts[3:])
    if not 2 <= len(parts) <= 5 or any(
        part.startswith(".") or not part.isprintable() for part in parts
    ):
        return None
    kind = MEDIA.get(parts[0])
    if (
        kind
        and Path(parts[-1]).suffix.casefold() in EXTENSIONS[kind]
        and not SENSITIVE.search(parts[-1])
    ):
        return kind
    return None


def _sources(home, folder, space):
    """Limit both visited entries and depth, including trees of unsupported files."""
    shelf = home.shelf(folder, space)
    pending = [shelf]
    max_depth = len(shelf) + 4 if home.v12 else 5
    budget = 1024
    while pending and budget:
        prefix = pending.pop()
        try:
            with home._folder(prefix) as directory, os.scandir(directory) as entries:
                for item in sorted(islice(entries, budget), key=lambda entry: entry.name.casefold()):
                    budget -= 1
                    if item.name.startswith(".") or not item.name.isprintable():
                        continue
                    if space == "life" and prefix == shelf and item.name in FOLDERS.values():
                        continue
                    parts = (*prefix, item.name)
                    info = item.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode) and len(parts) < max_depth:
                        pending.append(parts)
                    elif (
                        stat.S_ISREG(info.st_mode)
                        and info.st_nlink == 1
                        and info.st_size
                        and _media_kind(parts, v12=home.v12)
                    ):
                        yield {
                            "kind": MEDIA[folder],
                            "title": Path(item.name).stem,
                            "path": str(home.root.joinpath(*parts)),
                            "size": info.st_size,
                        }
        except OSError:
            continue


class FairyHome:
    def __init__(self, state_dir=None):
        configured = os.getenv("FAIRY_DATA_ROOT")
        self.data_root = Path(configured or state_dir or os.getenv("FAIRY_STATE_DIR", "var")).absolute()
        self.v12 = layout.is_v12(self.data_root)
        flat = self.v12 or self.data_root.name == "fairy"
        self.root = self.data_root if flat else self.data_root / "fairy"
        self.bound = bool(configured)

    def shelf(self, folder, space):
        if self.v12:
            return layout.media_parts(folder, space)
        return _legacy_shelf(folder, space)

    def source_key(self, path):
        """Preserve v1 bookmark, preference and withdrawal keys across a relocation."""
        parts = Path(path).relative_to(self.root).parts
        if self.v12:
            folder, space = _RESOURCE_PATHS[parts[:3]]
            parts = (*_legacy_shelf(folder, space), *parts[3:])
        return hashlib.sha256("/".join(parts).encode()).hexdigest()

    def _folder(self, parts=()):
        return walk(self.data_root, self.root.relative_to(self.data_root).parts + tuple(parts))

    def ensure(self):
        if not self.bound:
            self.data_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with walk(self.data_root, ()) as data:
            if self.root != self.data_root:
                try:
                    os.mkdir("fairy", 0o700, dir_fd=data)
                except FileExistsError:
                    pass
            with walk(data, self.root.relative_to(self.data_root).parts) as root:
                fcntl.flock(root, fcntl.LOCK_EX)
                if self.v12:
                    for parts in (*_RESOURCE_PATHS, *_VIEW_PATHS):
                        _ensure_path(root, parts)
                else:
                    for folder in (*MEDIA, *CATEGORIES):
                        _ensure_path(root, (folder,))
                    _write(root, "使用说明.txt", GUIDE)
        return self.root

    def sync(self, db):
        error = None
        try:
            self.ensure()
        except OSError as exc:
            # Reopen each projection under the pinned root even if a sibling
            # directory is unavailable. Withdrawals must reach unaffected files.
            error = exc
        with self._folder() as root:
            fcntl.flock(root, fcntl.LOCK_EX)
            views = _views(db)
            for parts, entries in _projection_files(views, self.v12).items():
                try:
                    with walk(root, parts) as directory:
                        document = {"生成者": "Fairy 自动更新", "记录": entries}
                        _write(
                            directory,
                            "current.json" if self.v12 else "当前记录.json",
                            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
                        )
                except OSError as exc:
                    # Propagate the failure after applying withdrawals in unaffected categories.
                    error = error or exc
            if error:
                raise error
        return {folder: len(entries) for folder, entries in views.items()}

    def discover_sources(self, limit=32, *, space="life"):
        """Interleave the shelves so one large library cannot hide all other media."""
        groups = zip_longest(*(_sources(self, folder, space) for folder in MEDIA))
        return list(islice((row for group in groups for row in group if row), max(0, min(256, limit))))

    def save_source(self, kind, filename, data, *, space="life"):
        """Publish a new upload by linking a fully written, same-directory temporary."""
        with self.stage_source(kind, filename, data, space=space) as publish:
            return publish()

    @contextmanager
    def stage_source(self, kind, filename, data, *, space="life"):
        """Prepare outside the writer lock. Call publish under the final policy check."""
        folder = next((name for name, activity in MEDIA.items() if activity == kind), None)
        if (
            not folder
            or not isinstance(filename, str)
            or not filename.isprintable()
            or any(char in filename for char in "/\\:")
            or filename != filename.strip()
            or len(filename.encode()) > 240
            or _media_kind((folder, filename)) != kind
            or not isinstance(data, bytes)
            or not data
        ):
            raise ValueError("invalid_home_source")
        if len(data) > (8 if kind == "read" else 128) * 1024 * 1024:
            raise ValueError("home_source_too_large")
        try:
            self.ensure()
            parts = self.shelf(folder, space)
            if not self.v12 and space != "life":
                with self._folder() as root:
                    _ensure_path(root, parts)
            with self._folder(parts) as directory, _staged(directory, data) as (temporary, original):
                linked = False

                def publish():
                    nonlocal linked
                    with self._folder(parts) as target:
                        staged = os.stat(temporary, dir_fd=directory, follow_symlinks=False)
                        if (
                            not os.path.samestat(os.fstat(directory), os.fstat(target))
                            or not os.path.samestat(original, staged)
                            or staged.st_nlink != 1
                            or staged.st_size != len(data)
                            or staged.st_mtime_ns != original.st_mtime_ns
                        ):
                            raise ValueError("home_source_unavailable")
                        os.link(
                            temporary,
                            filename,
                            src_dir_fd=directory,
                            dst_dir_fd=target,
                            follow_symlinks=False,
                        )
                        linked = True
                        # Readers intentionally reject multiply linked files. Complete
                        # publication before returning control to the owner transaction.
                        os.unlink(temporary, dir_fd=directory)
                    return {
                        "kind": kind,
                        "title": Path(filename).stem,
                        "path": str(self.root.joinpath(*parts, filename)),
                        "size": len(data),
                    }

                try:
                    yield publish
                except BaseException:
                    # On a failed commit, remove only the link that this upload created.
                    if linked:
                        try:
                            current = os.stat(filename, dir_fd=directory, follow_symlinks=False)
                            if os.path.samestat(original, current):
                                os.unlink(filename, dir_fd=directory)
                        except FileNotFoundError:
                            pass
                    raise
        except FileExistsError:
            raise ValueError("home_source_exists") from None
        except OSError:
            raise ValueError("home_source_unavailable") from None

    def read_source(self, path, *, max_bytes=8 * 1024 * 1024):
        """Reopen beneath a pinned folder even if discovery happened much earlier."""
        try:
            parts = Path(path).relative_to(self.root).parts
            if not _media_kind(parts, v12=self.v12):
                raise ValueError
            with self._folder(parts[:-1]) as directory:
                fd = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
                with os.fdopen(fd, "rb") as handle:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise ValueError
                    data = handle.read(max(0, max_bytes) + 1)
        except (OSError, ValueError):
            raise ValueError("home_source_unavailable") from None
        if len(data) > max_bytes:
            raise ValueError("home_source_too_large")
        return data
