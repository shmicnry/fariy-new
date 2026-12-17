"""Owner-only, relative file provenance. Existing paths and permissions remain authoritative."""
from collections import Counter, defaultdict
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import stat

from sqlalchemy import select, text

from . import resource_gate, storage_layout
from .home_storage import FairyHome, _ensure_path
from .mac_file_shares import walk as _walk
from .store import Record


ZONES = dict(identity="自我与身份", mind="识海与记忆", knowledge="知识与技能", work="工作空间",
             senses="感知与经历", growth="自主成长", tools="工具与模型", system="系统运行",
             backup="备份与恢复", archive="历史归档")
AREAS = dict(identity="identity", profile="identity", memory="mind", interests="mind",
             skills="knowledge", knowledge="knowledge", learning="knowledge", resources="knowledge",
             experiences="senses", settings="system", requests="system", models="tools",
             tools="tools", backups="backup", workspace="work", files="work", transfers="work")
SOURCES = dict(upload="文件中心上传", desktop="桌面任务", video="视频处理", tool="已验证工具",
               transfer="文件传输", voice="语音回复")
WORK = {"inbox": "收件箱", "downloads": "下载", "tasks": "进行中", "results": "已完成", "archive": "已归档"}
RECORDS = select(Record).where(Record.scope == "file_audit", Record.kind == "managed_file")


def walk(root, names):
    # A legacy root may include an attacker-replaced intermediate "fairy" directory.
    root = Path(root)
    if not root.is_absolute() or ".." in root.parts:
        raise ValueError("unsafe_catalog_root")
    return _walk(root.anchor, (*root.parts[1:], *names))


def _valid(name):
    return (name and name.casefold() not in storage_layout.WORKSPACE_SECRETS
            and name.casefold() not in {"mlx-env", "node_modules", "__pycache__"}
            and not name.startswith(".") and "/" not in name and "\\" not in name
            and name.isprintable() and len(os.fsencode(name)) <= 255)


def destination(name, *, stage="results", allowed_roots=None):
    """Choose a path only. The caller must still authorize, exclusively create and verify it."""
    if stage not in WORK or not _valid(name) or not os.getenv("FAIRY_DATA_ROOT"):
        raise ValueError("invalid_file_destination")
    home = FairyHome()
    folder = home.data_root / "workspace" / stage
    if allowed_roots is not None and not any(
            folder.resolve().is_relative_to(Path(path).resolve()) for path in allowed_roots):
        raise PermissionError("destination_not_allowed")
    try:
        with walk(home.data_root, ()) as fd:
            _ensure_path(fd, ("workspace", stage))
            return folder / name
    except OSError as error:
        raise ValueError("unsafe_workspace") from error


def _roots(state_dir=None):
    home = FairyHome(state_dir)
    data = home.data_root
    state = Path(state_dir or storage_layout.state_dir()).absolute()
    files = storage_layout.area(data, "files") if home.bound else state / "files"
    roots = {"files": Path(os.getenv("FAIRY_FILES_ROOT") or files).absolute(),
             "workspace": data / "workspace", "transfers": data / "transfers",
             "tools": state / "resource-tools"}
    if home.bound:
        roots.update({key: data / key for key in ("models", "identity")})
    if home.v12:
        roots.update({key: data / key for key in (*storage_layout.VIEWS.values(), "memory", "resources")})
    else:
        roots.update({key: home.root / name for name, key in storage_layout.VIEWS.items()})
        roots["growth"] = home.root / "evolution"
        for folder, key in storage_layout.MEDIA.items():
            roots[key] = home.root / folder
    if home.bound:
        roots["backups"] = data / "backups"
    return roots


def _version(info):
    return [info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size]


def _regular(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1


def _receipt(s, area, path):
    return s.scalar(RECORDS.where(text("payload::jsonb->>'area'=:area AND payload::jsonb->>'path'=:path")
                                  .bindparams(area=area, path=path)))


def _upload_key(rid, data):
    proof = [rid, data.get("version"), data.get("sha256")]
    return hashlib.sha256(json.dumps(proof).encode()).hexdigest()


def audio_receipt(s, media_ref):
    """Bind the owner's transcript to a verified upload, not just its display name."""
    path = Path(media_ref)
    if path.is_absolute() or not path.parts or not all(_valid(name) for name in path.parts):
        return
    row = _receipt(s, "files", media_ref)
    if row and row.status == "active":
        data = json.loads(row.payload)
        if data["origin"] == "upload" and data.get("sha256"):
            try:
                with walk(_roots()["files"], path.parts[:-1]) as directory:
                    info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
                if _regular(info) and _version(info) == data["version"]:
                    return _upload_key(row.id, data)
            except (ValueError, OSError):
                pass


def produced(db, s, path, *, origin, task_id, source_id=None, digest=None, expected=None):
    """Called inside the producer transaction only after a verified publication."""
    path = Path(path)
    try:
        for area, root in _roots().items():
            if area not in ("files", "workspace", "tools", "transfers") or not path.is_relative_to(root):
                continue
            relative = path.relative_to(root)
            if not relative.parts or not all(_valid(p) for p in relative.parts):
                return
            with walk(root, relative.parts[:-1]) as fd:
                info = os.stat(relative.name, dir_fd=fd, follow_symlinks=False)
            if not _regular(info) or expected is not None and _version(info) != _version(expected):
                return
            if expected is None and digest is not None and not _verified(root, relative, info, digest):
                return
            payload = dict(area=area, path=str(relative), origin=origin, task_id=task_id,
                           source_id=source_id, version=_version(info), sha256=digest)
            row = _receipt(s, area, str(relative))
            if row is None:
                db.add(s, "file_audit", "managed_file", payload)
                return
            previous = json.loads(row.payload)
            if row.status != "active" or any(previous.get(k) != v for k, v in payload.items()):
                row.status = "active"
                row.payload = json.dumps(payload, ensure_ascii=False)
                row.revision += 1
            return
    except (OSError, ValueError):
        # Never retry a completed external action just because its metadata became unavailable.
        logging.getLogger(__name__).warning("File provenance unavailable")


def voice_receipt(db, s, turn, metadata):
    # Private publication proof never becomes part of a chat or model prompt.
    proof = metadata.pop("_file_proof", None)
    if proof and turn.status == "completed":
        path, info, digest = proof
        produced(db, s, path, origin="voice", task_id=turn.id, digest=digest, expected=info)


def removed(s, relative):
    if not relative.startswith(".shares/") and (row := _receipt(s, "files", relative)):
        s.delete(row)


def transfer(directory, digest, *, publish=None):
    from .home_storage import _staged
    from .mobile_files import publish_upload

    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("invalid_transfer")
    with walk(directory, ()) as fd:
        if publish is not None:
            with _staged(fd, publish) as (staged, _):
                try:
                    publish_upload(fd, staged, digest)
                except FileExistsError:
                    pass  # Identical uploads may share one immutable blob.
        flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
        with os.fdopen(os.open(digest, flags, dir_fd=fd), "rb") as f:
            if not _regular(os.fstat(f.fileno())):
                raise ValueError("untrusted_transfer")
            content = f.read(1048577)
            if len(content) > 1048576 or hashlib.sha256(content).hexdigest() != digest:
                raise ValueError("changed_transfer")
            return content, os.fstat(f.fileno())


def uploaded(db, root, relative, digest, *, expected=None):
    if not relative.startswith(".shares/"):
        with db.tx() as s:
            produced(db, s, root.absolute() / relative, origin="upload", task_id=None, digest=digest, expected=expected)


def renamed(db, root, old, target):
    """Rekey only proven receipts. The chat path is immutable and must not bind a replacement."""
    from .mobile_attachments import withdraw_file_evidence

    if old.startswith(".shares/"):
        return
    with db.tx() as s:
        for row in s.scalars(RECORDS.where(text("payload::jsonb->>'area' = 'files'"))):
            data = json.loads(row.payload)
            path = data["path"]
            if path != old and not path.startswith(old + "/"):
                continue
            new = target + path[len(old):]
            if not all(_valid(name) for name in new.split("/")):
                continue
            try:
                with walk(root, Path(new).parts[:-1]) as fd:
                    info = os.stat(Path(new).name, dir_fd=fd, follow_symlinks=False)
                version = _version(info)
                previous = data["version"]
                if not _regular(info) or previous[:2] + previous[3:] != version[:2] + version[3:]:
                    continue
            except (OSError, KeyError):
                continue
            removed(s, new)
            data.update(path=new, version=version)
            row.payload = json.dumps(data)
            row.revision += 1
        paths = s.scalars(text("""SELECT DISTINCT media_ref FROM chat_messages
            WHERE media_ref=:old OR starts_with(media_ref, :old || '/')"""), {"old": old})
        for path in paths:
            withdraw_file_evidence(s, path)


def _verified(root, relative, info, sha256):
    # Only recheck previously attested file contents, never open unclaimed owner material.
    if not sha256 or info.st_size > 512 * 1024 * 1024:
        return False
    with walk(root, relative.parts[:-1]) as fd:
        with os.fdopen(os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
            if _version(os.fstat(f.fileno())) != _version(info):
                return False
            actual = hashlib.file_digest(f, "sha256").hexdigest()
            return sha256 == actual and _version(os.fstat(f.fileno())) == _version(info)


def _links(service, s, *, relative=None, tracing=False):
    from .cognition_snapshot import cognition_snapshot

    refs = defaultdict(list)
    groups, suppressed = cognition_snapshot(service, file_session=s)
    mind = defaultdict(dict)
    for kind in ("memory", "goal", "course"):
        for record in groups[kind]:
            excerpt = (record.get("text") or record.get("title") or record.get("topic") or "") if tracing else ""
            for evidence in record["evidence_ids"]:
                mind[evidence][record["id"]] = (kind, excerpt[:512])
    rows = s.execute(text("""
        SELECT m.media_ref, m.role, m.msg_id, m.session_id, t.id,
               CASE WHEN :tracing THEN left(coalesce(nullif(m.asr_text,''),m.content),1024) END AS excerpt,
               t.payload::jsonb->>'audio_upload' AS audio_upload,
               t.payload::jsonb#>>'{model_route,attachment_sha256}' AS digest,
               e.id evidence, e.payload::jsonb - 'text' AS policy, e.status
        FROM chat_messages m JOIN records t ON t.id=m.turn_id
        JOIN records e ON e.id=t.payload::jsonb->>'evidence_id' AND e.kind='evidence'
        LEFT JOIN records topic ON topic.id=m.session_id
        WHERE m.media_ref IS NOT NULL AND t.scope='owner' AND e.scope='owner'
          AND (CAST(:relative AS text) IS NULL OR m.media_ref=:relative)
          AND e.status='active' AND t.status NOT IN ('deleted','invalidated')
          AND NOT (e.payload::jsonb ? 'attachment_file_removed')
          AND NOT (t.payload::jsonb ? 'retried_by')
          AND coalesce(t.payload::jsonb->>'owner_chat','true') = 'true'
          AND ((m.session_id='legacy' AND topic.id IS NULL) OR
               (topic.kind='chat_session' AND topic.scope='owner' AND topic.status='active'))
    """), {"tracing": tracing, "relative": relative})
    for r in rows:
        if r.evidence in suppressed or r.id in suppressed or r.session_id in suppressed:
            continue
        evidence = Record(kind="evidence", status=r.status, payload=json.dumps(r.policy))
        if service.source_eligible(evidence):
            refs[r.media_ref].append((r, mind[r.evidence]))
    return refs


def _inventory(root, parts, failures):
    try:
        with walk(root, parts) as fd, os.scandir(fd) as listing:
            for item in listing:
                if not _valid(item.name):
                    continue
                try:
                    info = item.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                path = (*parts, item.name)
                if stat.S_ISDIR(info.st_mode):
                    if len(path) < 32:
                        yield from _inventory(root, path, failures)
                    else:
                        failures.add(root)
                elif _regular(info):
                    yield Path(*path), info
    except FileNotFoundError:
        pass
    except OSError:
        failures.add(root)


def _classify(area, path, info, receipt, tasks, linked, stale):
    key = path.parts[0]
    zone = AREAS.get(area, "growth" if area == "growth" else "knowledge")
    purpose, source = ZONES[zone], "已有资料"
    stage, reason = "保留", "保留原位置和已有引用"
    origin = receipt.get("origin")
    task = tasks.get(receipt.get("task_id"))
    refs = {task.id} if task else set()
    if area == "workspace":
        if key == "evolution":
            zone, source, purpose = "growth", "成长记录", "反思与验证"
        elif key == "archive":
            zone, stage, purpose = "archive", "已归档", "历史成果"
        else:
            stage = WORK.get(key, "保留")
            purpose = WORK.get(key, "日常文件")
    if area in ("files", "transfers"):
        purpose, stage = "收件箱", "待整理"
    if origin:
        source = SOURCES[origin]
    if origin in ("video", "desktop", "transfer"):
        purpose = "任务成果" if origin != "transfer" else "传输文件"
        stage, reason = "已完成", "关联任务仍可追溯"
        if task is None:
            stale = True
        elif task.status == "paused":
            stage, reason = "暂停", "任务已暂停，保留现场"
        elif task.status in ("active", "pending", "queued", "running") and origin != "transfer":
            stage, reason = "进行中", "任务仍在使用"
        elif task.status != "completed" and origin != "transfer":
            stale = True
        elif (origin != "transfer" and max(info.st_mtime, datetime.fromisoformat(task.created_at).timestamp())
              < datetime.now().timestamp() - 30 * 86400):
            zone, stage, reason = "archive", "已归档", "已完成满 30 天，保留原路径"
    if origin == "voice" and not linked:
        stale = True
    if origin == "tool" and task is None:
        stale = True
    if linked:
        for row, edges in linked:
            refs.update([row.id, *edges])
        memory = any(edges for _, edges in linked)
        source = "语音回复" if linked[0][0].role == "assistant" else "对话附件"
        zone, purpose, stage, reason = "senses", "对话记录", "使用中", "对话仍引用原文件"
        if memory:
            zone, purpose, reason = "mind", "识海依据", "记忆、课程或目标仍依赖该来源"
    if stale:
        zone = AREAS.get(area, zone)
        purpose, source, stage, reason, refs = "原位置保留", "来源待核实", "待确认", "内容或出处变化，暂停沿用旧关联", set()
    return dict(zone=zone, purpose=purpose, source=source, stage=stage, reason=reason, references=len(refs))


def _media_ratings(s):
    from .home_media import _library_state, _preferences

    keys = [json.loads(row.payload)["source"] for row in s.scalars(_preferences())]
    if not keys:
        return {}
    excluded, ratings = _library_state(s, keys)
    return {k: v for k, v in ratings.items() if k not in excluded}


def _inventory_rows(roots, failures):
    visited = 0
    for area, root in roots.items():
        for path, info in _inventory(root, (), failures):
            visited += 1
            if visited > 25000:
                failures.add(root)
                return
            key = hashlib.sha256(f"{area}/{path}".encode()).hexdigest()
            yield key, area, path, info


def _scan(service, state_dir, *, lookup=None):
    from . import file_detail

    home = FairyHome(state_dir)
    roots = _roots(state_dir)
    failures = set()
    inventory = _inventory_rows(roots, failures)
    area, relative = None, None
    query = RECORDS.where(Record.status == "active")
    if lookup is not None:
        # Locate by server-generated id before querying any private provenance.
        try:
            hit = next((r for r in inventory if r[0] == lookup.key), None)
        finally:
            inventory.close()
        if hit is None:
            return [], bool(failures)
        inventory = [hit]
        area, relative = hit[1], str(hit[2])
        query = query.where(text("payload::jsonb->>'area'=:area AND payload::jsonb->>'path'=:path")
                            .bindparams(area=area, path=relative))
    with service.db.sessions() as s:
        s.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        receipts = {(d["area"], d["path"]): dict(d, rid=row.id) for row in s.scalars(query)
                    if (d := json.loads(row.payload)).get("origin") in SOURCES}
        ids = {d["task_id"] for d in receipts.values() if d.get("task_id")}
        tasks = {r.id: r for r in s.execute(select(Record.id, Record.status, Record.kind, Record.created_at).where(
            Record.scope == "owner", Record.id.in_(ids),
            Record.status.not_in(("deleted", "invalidated", "revoked", "uninstalled"))))}
        for key, task in list(tasks.items()):
            if task.kind == "resource_copy":
                copy = json.loads(s.get(Record, key).payload)
                if not all(resource_gate.source_live(s, {"turn_id": copy[k]}) for k in ("source_id", "turn_id")):
                    del tasks[key]
        links = (_links(service, s, relative=relative, tracing=lookup is not None and lookup.trace)
                 if area in (None, "files") else {})
        library = area in (None, "resources") or area in storage_layout.MEDIA.values()
        ratings = _media_ratings(s) if library else {}
        access = file_detail.library_access(s) if library else None
        transfers = {r.id: r.filename for r in s.execute(text("""
            SELECT id, payload::jsonb->>'filename' AS filename FROM records
            WHERE kind='file_transfer' AND scope='owner' AND status='active' AND id=ANY(CAST(:ids AS text[]))
        """), {"ids": list(ids)})} if ids else {}
    rows = []
    for key, area, path, info in inventory:
        relative = str(path)
        root = roots[area]
        receipt = receipts.get((area, relative), {})
        stale = False
        try:
            if receipt and receipt.get("version") != _version(info):
                old = receipt.get("version")
                # Different byte counts cannot represent the same published edition.
                stale = (not isinstance(old, list) or len(old) != 5 or old[-1] != info.st_size
                         or not _verified(root, path, info, receipt.get("sha256")))
            matches = []
            if area == "files" and not stale:
                for row, edges in links.get(relative, []):
                    if row.role == "assistant":
                        if receipt.get("origin") != "voice" or receipt.get("task_id") != row.id:
                            continue
                    elif row.audio_upload:
                        if (receipt.get("origin") != "upload"
                                or _upload_key(receipt["rid"], receipt) != row.audio_upload):
                            continue
                    elif row.digest:
                        if row.digest != receipt.get("sha256") and not _verified(root, path, info, row.digest):
                            continue
                    else:
                        continue
                    matches.append((row, edges))
                stale |= bool(links.get(relative) and not matches)
        except OSError:
            failures.add(root)
            continue
        plan = _classify(area, path, info, receipt, tasks, matches, stale)
        # Media preference keys are stable across v1 -> v12 and only apply to the life shelf.
        if ratings and (area == "resources" and len(path.parts) >= 3 and path.parts[1] == "life"
                        and path.parts[0] in storage_layout.MEDIA.values()
                        or area in storage_layout.MEDIA.values() and path.parts[0] not in ("研究空间", "工作空间")):
            score = ratings.get(home.source_key(root / path))
            if score:
                plan.update(stage="优先使用" if score > 0 else "仅手动选择",
                            reason="沿用你对这个位置设置的资料偏好", references=1)
        stamp = datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()
        item = dict(id=key, area=area, path=relative, name=path.name, size=info.st_size,
                    updated_at=stamp, **plan)
        task = tasks.get(receipt.get("task_id"))
        file_detail.describe(item, home, root, path, info, access, transfers.get(receipt.get("task_id")),
                             task, matches, lookup)
        rows.append(item)
    return rows, bool(failures)


def catalog(service, *, zone=None, view="all", offset=0, limit=50, state_dir=None):
    if view not in ("all", "recent", "pending"):
        from .service import fail
        fail(422, "unknown_file_view")
    rows, partial = _scan(service, state_dir)
    counts = Counter(r["zone"] for r in rows)
    pending = sum(r["stage"] == "待确认" for r in rows)
    selected = [r for r in rows if not zone or r["zone"] == zone]
    if view == "recent":
        selected = [r for r in selected if r["zone"] not in ("backup", "tools", "system")]
    elif view == "pending":
        selected = [r for r in selected if r["stage"] == "待确认"]
    selected.sort(key=lambda r: (r["updated_at"], r["id"]), reverse=True)
    return dict(view=view, zones=[dict(key=k, title=v, count=counts[k]) for k, v in ZONES.items()],
                total=len(selected), items=selected[offset:offset+limit], pending=pending, partial=partial)


def row_live(root, path):
    if path.is_absolute() or not path.parts or not all(_valid(p) for p in path.parts):
        return None
    try:
        with walk(root, path.parts[:-1]) as fd:
            os.stat(path.name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return None


def overview(db):
    with db.sessions() as s:
        row = s.scalar(select(Record).where(Record.scope == "file_audit", Record.kind == "file_overview"))
        if row:
            doc = json.loads(row.payload)
            return {key: int(doc["counts"].get(key, 0)) for key in ZONES} | {"pending": int(doc["pending"])}


def organize(db, state_dir):
    """One local projection per worker cycle, never a new copy of the contents."""
    from .memories import MemoryService

    home = FairyHome(state_dir)
    if not home.bound or getattr(db, "standby", False):
        return
    service = MemoryService(db)
    with walk(home.data_root, ()) as fd:
        for name in WORK:
            _ensure_path(fd, ("workspace", name))
    rows, partial = _scan(service, state_dir)
    if partial:
        return
    roots = _roots(state_dir)
    by_id = {(row["area"], row["path"]): row for row in rows}
    # Keep only aggregate counts in the general projection. Paths stay owner-only.
    counts = Counter(row["zone"] for row in rows)
    summary = dict(counts=dict(counts), pending=sum(row["stage"] == "待确认" for row in rows))
    with db.tx() as s:
        for receipt in s.scalars(RECORDS.where(Record.status == "active")):
            data = json.loads(receipt.payload)
            item = by_id.get((data["area"], data["path"]))
            if not item:
                # A producer may have finished between inventory and the writer lock.
                path = Path(data["path"])
                root = roots.get(data["area"])
                if root and row_live(root, path) is False:
                    receipt.status = "missing"
                    receipt.revision += 1
                continue
            plan = {k: item[k] for k in ("zone", "stage", "references")}
            if plan != data.get("plan"):
                data["plan"] = plan
                receipt.payload = json.dumps(data, ensure_ascii=False)
                receipt.revision += 1
        row = s.scalar(select(Record).where(Record.scope == "file_audit", Record.kind == "file_overview"))
        if row is None:
            db.add(s, "file_audit", "file_overview", summary)
        elif json.loads(row.payload) != summary:
            row.payload = json.dumps(summary)
            row.revision += 1
    return summary
