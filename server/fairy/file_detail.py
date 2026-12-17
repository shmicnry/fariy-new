"""Owner reads of a catalog edition. No client-supplied filesystem path is opened."""

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import text

from . import file_plan, home_spaces, storage_layout
from .home_storage import SENSITIVE, _media_kind
from .mobile_files import file_mime, stream_file

_TEXT_LIMIT = 2 * 1024 * 1024
_DOWNLOAD = {".docx", ".xlsx", ".pptx", ".epub", ".rtf", ".pages", ".numbers"}
_MEDIA = {
    "audio": {".wav", ".mp3", ".m4a", ".aac", ".aiff", ".aif", ".flac", ".ogg", ".opus", ".caf"},
    "video": {".mp4", ".mov", ".mkv", ".m4v", ".webm"},
    "image": {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp", ".avif"},
}
_TITLES = {"memory": "记忆", "course": "课程", "goal": "目标"}


def library_access(s):
    """Read withdrawals and space policy once per snapshot, including old shelves."""
    spaces = {space for space in storage_layout.SPACES if "search" in home_spaces.policy(s, space)["tools"]}
    rows = s.execute(text("""
        SELECT DISTINCT ON (space, key) space, key, status FROM (
            SELECT COALESCE(payload::jsonb->>'space','life') AS space, payload::jsonb->>'source_key' AS key,
                   (payload::jsonb->>'version')::integer AS version, created_at, id, status
            FROM records WHERE scope='owner' AND kind='home_knowledge'
        ) sources WHERE key IS NOT NULL ORDER BY space,key,version DESC,created_at DESC,id DESC
    """))
    return spaces, {(space, key) for space, key, status in rows if status != "active"}


def _allowed(area, home, root, path, access, transfer):
    if area in ("files", "workspace", "growth"):
        return True
    if area == "transfers":
        return bool(transfer and file_plan._valid(transfer))
    if area != "resources" and area not in storage_layout.MEDIA.values():
        return False
    parts = (root / path).relative_to(home.root).parts
    if not _media_kind(parts, v12=home.v12):
        return False
    space = parts[2] if home.v12 else next(
        (k for k, v in home_spaces.FOLDERS.items() if parts[1] == v), "life")
    spaces, revoked = access
    return space in spaces and (space, home.source_key(root / path)) not in revoked


def _preview(item, home, root, path, access, transfer):
    # Cataloguing a backup, identity file or projection grants no read authority.
    if any(SENSITIVE.search(part) for part in path.parts) or (transfer and SENSITIVE.search(transfer)):
        return "none"
    if not _allowed(item["area"], home, root, path, access, transfer):
        return "none"
    suffix = Path(transfer or item["name"]).suffix.lower()
    if (suffix in (".txt", ".md", ".csv", ".tsv", ".srt", ".vtt")
            or item["zone"] == "growth" and path.name == "current.json"):
        return "text" if item["size"] <= _TEXT_LIMIT else "download"
    if suffix == ".pdf":
        return "pdf"
    if suffix in _DOWNLOAD:
        return "download"
    return next((kind for kind, extensions in _MEDIA.items() if suffix in extensions), "none")


@dataclass
class Lookup:
    key: str
    trace: bool
    path: Path | None = None
    root: Path | None = None
    stamp: list | None = None
    links: list | None = None
    name: str = ""


def _traces(item, task, matches):
    links = {}
    for row, edges in matches:
        links[row.id] = dict(kind="chat", id=row.id, title="Fairy 的回复" if row.role == "assistant" else "我的消息",
                             message_id=row.msg_id, session_id=row.session_id, turn_id=row.id, text=row.excerpt)
        for rid, (kind, excerpt) in edges.items():
            links[rid] = dict(kind=kind, id=rid, title=_TITLES[kind], text=excerpt)
    if task and task.id not in links and task.kind != "turn":
        links[task.id] = dict(kind="task", id=task.id, title=item["source"], text=item["reason"])
    return list(links.values())


def describe(item, home, root, path, info, access, transfer, task, matches, lookup):
    if item["stage"] == "待确认":
        task, matches, transfer = None, [], None
    item["preview"] = _preview(item, home, root, path, access, transfer)
    # A stale URL also stops working when its authority or live evidence changes.
    stamp = file_plan._version(info)
    links = sorted((row.msg_id, sorted(edges)) for row, edges in matches)
    proof = [item["id"], stamp, item["preview"], transfer, task and task.id, links]
    item["version"] = hashlib.sha256(json.dumps(proof).encode()).hexdigest()
    if lookup is not None:
        lookup.root, lookup.path, lookup.stamp = root, path, stamp
        if lookup.trace:
            lookup.links = _traces(item, task, matches)
        lookup.name = transfer or path.name


def _resolve(service, state_dir, key, version, *, trace=False):
    lookup = Lookup(key, trace)
    rows, _ = file_plan._scan(service, state_dir, lookup=lookup)
    if not rows:
        raise HTTPException(404, "file_not_found")
    item = rows[0]
    if item["version"] != version:
        raise HTTPException(409, "file_version_changed")
    mime = file_mime(lookup.name)
    if item["preview"] == "text":
        mime = "text/plain"
    if item["preview"] in ("download", "none"):
        mime = "application/octet-stream"
    return item, lookup, mime


def register(api, service, file_owner, state_dir):
    router = APIRouter(prefix="/files/organization", dependencies=[Depends(file_owner)])

    @router.get("/{id}")
    def file_details(id: str, response: Response, version: str = Query(pattern="^[0-9a-f]{64}$")):
        item, lookup, mime = _resolve(service, state_dir, id, version, trace=True)
        response.headers["Cache-Control"] = "private, no-store"
        reason = ""
        if item["preview"] == "none":
            reason = "此文件受保护或格式暂不支持，仅显示管理信息。"
        elif item["stage"] == "待确认":
            reason = "仅显示当前文件。旧关联未经核实，已暂停引用。"
        return dict(item=item, mime_type=mime, links=lookup.links, reason=reason)

    @router.head("/{id}/content", operation_id="head_catalog_file")
    @router.get("/{id}/content", operation_id="read_catalog_file")
    def file_content(id: str, request: Request, version: str = Query(pattern="^[0-9a-f]{64}$"),
                     download: bool = False):
        item, lookup, mime = _resolve(service, state_dir, id, version)
        if item["preview"] == "none":
            raise HTTPException(403, "file_access_denied")
        try:
            with file_plan.walk(lookup.root, lookup.path.parts[:-1]) as parent:
                fd = os.open(lookup.path.name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent)
        except OSError:
            raise HTTPException(404, "file_not_found")
        return stream_file(fd, lookup.name, request, version=version, pinned=lookup.stamp, mime=mime, download=download)

    api.include_router(router)
