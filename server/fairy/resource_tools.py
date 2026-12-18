"""Owner-only V19 local tools, verified practice and read-only companion work."""
import asyncio
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from datetime import datetime
from pathlib import Path
import re

from fastapi import APIRouter, Depends, HTTPException
from starlette.concurrency import run_in_threadpool

from . import (file_plan, file_scratch, live_priority, media_extract, peer_tasks, resource_gate as gate,
               resource_install, resource_video, web_search)
from .home import _change, _rows
from .home_routes import private
from .initiative import DATA
from .service import fail
from .store import Record, view

_VIDEO = (r"(?:刚才(?:上传)?的|上(?:传|一条)的|这|这个|那|这一|我发的)?(?:段|个)?"
          r"(?:视频|短片|附件)(?:文件)?")
_COMPRESSION = re.compile(
    r"(?:请|帮我|麻烦你|给我|把|将)*"
    rf"(?:压缩(?:一下)?{_VIDEO}|{_VIDEO}压(?:缩)?(?:一下)?)"
    r"(?:到|成|至|为)?(?:不超过|小于)?([1-9][0-9]{0,2})(M|MB|兆)(?:内|以内|以下)?"
    r"(?:[，,、]?(?:保留声音|保留音轨|保留音频|保留原声|不动原件|不改原件|保留原件|原件不动|别动原件|和原件|生成副本))*[。！!]*",
    re.I,
)
_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fairy-video")
_NO_TOOL = ("本机没有可用的 FFmpeg，未生成副本。可以先用已有的视频软件导出副本，"
            "或在工具页核对下载来源、安装和试运行授权。未经确认不会下载、安装或上传视频。")


def match_compression(words):
    result = _COMPRESSION.fullmatch(re.sub(r"[ \t]", "", words))
    return int(result[1]) if result else None


def _asks_about_compression(words):
    compact = re.sub(r"[ \t]", "", words)
    question = re.sub(r"^(?:请问)?(?:你)?(?:能不能|能否|能|可以|会)?", "", compact)
    question = re.sub(r"(?:吗|么)?[？?]?$", "", question)
    return (match_compression(question) or
            re.fullmatch(rf"(?:帮我|把|给我)*(?:压缩{_VIDEO}|{_VIDEO}压缩)", question))


def _busy(db):
    return db.resource_busy()


def _tool(s):
    path = media_extract._ffmpeg()
    return resource_video.Tool.from_path(path) if path else resource_install.verified(s) or resource_video.native()


def _skills(s, tool):
    return _rows("resource_skill").where(DATA["version"].astext == tool.version,
                                         DATA["host"].astext == gate.host())


def _record_skill(db, s, tool, proof, stamp):
    row = s.scalar(_skills(s, tool).where(DATA["encoder"].astext == proof["encoder"],
                                         DATA["epoch"].astext == str(stamp["epoch"])).limit(1))
    data = view(row) if row else {}
    samples = list(dict.fromkeys([*data.get("samples", []), proof["source_sha256"]]))[:2]
    status = "verified" if len(samples) > 1 else "learning"
    sources = list(dict.fromkeys([*data.get("source_ids", []), *stamp.get("source_ids", [])]))[:8]
    if row:
        _change(row, status, samples=samples, source_ids=sources)
    else:
        db.add(s, "owner", "resource_skill", {
            "host": stamp["host"], "epoch": stamp["epoch"], "version": tool.version,
            "samples": samples, "source_ids": sources, "encoder": proof["encoder"]}, status)


def _source(s, turn):
    if turn.get("media_type") in ("file", "video"):
        return turn
    prior = s.scalar(_rows("turn").where(
        Record.id != turn["id"], DATA["session_id"].astext == turn.get("session_id"),
        DATA["media_type"].astext.in_(("video", "file")),
    ).limit(1))
    if prior and gate.source_live(s, {"turn_id": prior.id}):
        data = view(prior)
        if (data.get("model_route") or {}).get("attachment_sha256"):
            return data
    fail(409, "select_video")


def _status(row):
    data = view(row)
    if row.status == "completed":
        return (("已改用本机视频转换器。" if data.get("fallback") else "")
                + f"已生成「{data['filename']}」，共 {data['size']:,} 字节。"
                "已核验大小、主音轨、完整解码、时长和原件校验值。副本在原视频同一目录。")
    if row.status == "cancelled":
        return "已取消，后续不会发布副本。"
    if row.status == "running" and datetime.fromisoformat(data["expires"]) > gate.clock():
        return "正在本机生成副本，通话期间会暂停。可说「查看压缩结果」或「取消视频压缩」。"
    if row.status in ("unknown", "running"):
        return "上次操作结果待核实，暂不重复执行。"
    return ("未生成副本。未能核验完整视频和声音，或原件、权限、可用资源已变化。"
            "请提供带声音的 MP4 或 MOV 视频，必要时放宽大小限制。")


def _copy_state(s, rid):
    row = gate.get(s, rid, "resource_copy")
    data = view(row)
    gate.require(s, data)
    if (row.status != "running" or gate.clock() >= datetime.fromisoformat(data["expires"])
            or not gate.source_live(s, data) or not gate.source_live(s, {"turn_id": data["source_id"]})):
        fail(409, "copy_withdrawn")
    return row


def _copy(db, root, rid, reference, tool, limit, preferred, expected):
    try:
        def guard():
            with db.sessions() as s:
                _copy_state(s, rid)

        with file_scratch.workspace("video") as folder:
            output = folder / "verified.mp4"
            source = folder / ("input" + Path(reference).suffix.lower())
            guard()
            primary = tool
            try:
                proof = resource_video.prepare(root, reference, source, output, limit, tool,
                                               lambda: _busy(db), guard, preferred, expected)
            except ValueError as exc:
                # Only a known encoder failure in private scratch space is safe to retry.
                if str(exc) != "unverified_copy" or primary.path == resource_video.AVCONVERT:
                    raise
                guard()
                candidate = resource_video.native()
                if not candidate:
                    raise
                with db.sessions() as s:
                    if _tool(s) != primary:
                        fail(409, "tool_version_changed")
                import hashlib
                with source.open("rb") as original:
                    digest = hashlib.file_digest(original, "sha256").hexdigest()
                tool = candidate
                proof = resource_video.prepare(root, reference, source.with_name("retry" + source.suffix),
                                               output, limit, tool, lambda: _busy(db), guard, "", digest)
                proof["fallback"] = True

            def commit(filename, release):
                with db.tx() as s:
                    row = _copy_state(s, rid)
                    if _tool(s) != primary or (tool != primary and resource_video.native() != tool):
                        fail(409, "tool_version_changed")
                    task = view(row)
                    _record_skill(db, s, tool, proof, task)
                    _change(row, "completed", filename=filename, **proof)
                    s.flush()
                    release()
                    path = root.absolute() / Path(reference).with_name(filename)
                    file_plan.produced(db, s, path, origin="video", task_id=rid,
                                       source_id=task["source_id"], digest=proof["output_sha256"])
            resource_video.publish(root, reference, output, rid, proof, commit)
    except (HTTPException, OSError, ValueError) as exc:
        with db.tx() as s:
            row = gate.get(s, rid, "resource_copy")
            if row.status == "running":
                code = exc.detail if isinstance(exc, HTTPException) else "copy_unverified"
                _change(row, "blocked", code=code)
                if isinstance(exc, ValueError):
                    for skill in s.scalars(_skills(s, tool)):
                        _change(skill, "blocked", samples=[], code=code)
    finally:
        resource_video.SLOT.release()
    with db.sessions() as s:
        return _status(gate.get(s, rid, "resource_copy"))


def _start_copy(db, turn, root, limit):
    if limit > 128:
        return "请指定 1 到 128 MB 的副本上限，原件会保留。"
    if not resource_video.SLOT.acquire(blocking=False):
        return "本机视频任务仍在执行，未重复生成。可以先查看压缩结果。"
    submitted = False
    try:
        with db.tx() as s:
            stamp = gate.require(s)
            tool = _tool(s)
            if not tool:
                return _NO_TOOL
            source = _source(s, turn)
            reference = source.get("media_ref", "")
            if Path(reference).suffix.lower() not in (".mp4", ".mov", ".m4v"):
                fail(409, "select_video")
            job = {**stamp, "turn_id": turn["id"], "source_id": source["id"],
                   "topic": turn.get("session_id") or "legacy", "expires": gate.expires(180),
                   "limit": limit * 1_000_000,
                   "source_ids": list(dict.fromkeys(
                       [turn["id"], turn["evidence_id"], source["id"], source["evidence_id"]]))}
            existing = s.scalar(_rows("resource_copy").where(
                DATA["source_id"].astext == source["id"],
                Record.status.in_(("running", "unknown"))).limit(1))
            if existing:
                return _status(existing)
            row = db.add(s, "owner", "resource_copy", job, "running")
            skill = s.scalar(_skills(s, tool).where(Record.status == "verified",
                DATA["epoch"].astext == str(stamp["epoch"])).limit(1))
            preferred = view(skill)["encoder"] if skill else ""
            expected = (source.get("model_route") or {}).get("attachment_sha256")
        future = _EXECUTOR.submit(_copy, db, root, row.id, reference, tool, job["limit"], preferred, expected)
        submitted = True
        try:
            # Do not hold the conversational turn while a long transcode is in progress.
            return future.result(timeout=1.8)
        except TimeoutError:
            return _status(row)
    finally:
        if not submitted:
            resource_video.SLOT.release()


def _copy_reply(db, turn, cancel):
    with db.tx() as s:
        row = s.scalar(_rows("resource_copy").where(
            DATA["topic"].astext == (turn.get("session_id") or "legacy")).limit(1))
        if not row or not gate.source_live(s, view(row)):
            return "本次对话没有可用的压缩记录。"
        if cancel and row.status == "running":
            _change(row, "cancelled")
        return _status(row)


def snapshot(s):
    tools = []
    skills = []
    pending = 0
    peers = 0
    try:
        from .embodiment import require_active
        epoch = require_active(s)
        from .software_skills import repertoire
        skills.extend(repertoire(s))
        local = media_extract._ffmpeg()
        if local:
            tool = resource_video.Tool.from_path(local)
            tools.append("本机有 FFmpeg，可核验视频副本")
            if s.scalar(_skills(s, tool).where(
                    Record.status == "verified", DATA["epoch"].astext == str(epoch)).limit(1)):
                skills.append("视频副本 · 已核对两个不同样例")
        if native := resource_video.native():
            tools.append("本机有 macOS 视频转换器，可验证带声音的视频副本")
            if s.scalar(_skills(s, native).where(
                    Record.status == "verified", DATA["epoch"].astext == str(epoch)).limit(1)):
                skills.append("系统视频转换 · 已核对两个不同样例")
        if web_search.search_url():
            tools.append("可查询公开工具资料")
        for peer in peer_tasks.paired(s):
            peers += 1
            pending += sum(1 for row in s.scalars(peer_tasks.operations(peer.id).where(
                Record.status.in_(peer_tasks.ACTIVE))) if peer_tasks.valid(s, view(row)))
        for row in s.scalars(_rows("resource_install").where(
                DATA["host"].astext == gate.host(), DATA["epoch"].astext == str(epoch))):
            data = view(row)
            if row.status == "verified" and data["candidate"] == resource_install.candidate():
                skills.append("独立 FFmpeg · 合成样例通过，使用前重验")
            elif row.status in ("pending", "approved", "testing", "downloaded", "installed"):
                pending += 1
        pending += sum(1 for _ in s.scalars(_rows("resource_copy", "running")))
    except (HTTPException, OSError, ValueError):
        tools.append("工具可用性待重新核对")
    return dict(peers=peers, tools=tools, skills=skills, pending=pending,
                summary=f"已配对书目设备 {peers} 台，待处理 {pending} 项")


async def handle(service, turn, text, root):
    if turn.get("call_only") or not turn.get("owner_chat"):
        return None
    words = text.strip().rstrip("。！!")
    limit = match_compression(words)
    try:
        if limit:
            reply = await run_in_threadpool(_start_copy, service.db, turn, root, limit)
        elif turn.get("media_type", "text") not in ("text", "audio"):
            return None
        elif words in ("查看压缩结果", "取消视频压缩"):
            reply = _copy_reply(service.db, turn, words == "取消视频压缩")
        elif _asks_about_compression(words):
            with service.db.sessions() as s:
                reply = ("可以在本机生成视频副本。请指定视频和大小上限，副本会保留主音轨。"
                         if _tool(s) else _NO_TOOL)
        else:
            reply = peer_tasks.chat(service.db, turn, words)
        if not reply:
            return None
    except asyncio.CancelledError:
        service.finish_turn(turn["id"], error="request_cancelled")
        raise
    except (OSError, ValueError, HTTPException) as exc:
        reply = ("请先在这次对话中上传要压缩的 MP4 或 MOV 视频。"
                 if isinstance(exc, HTTPException) and exc.detail == "select_video"
                 else "资源、来源或任务授权已变化，结果待核对，暂不重复执行。")
    return service.finish_turn(turn["id"], text=reply, focus="核对本机工具与协作回执",
                               metadata={"provider": "resources", "cloud_used": False})


def register(app, api, db, owner, busy=lambda: False):
    def realtime():
        return busy() or live_priority.busy(db)
    db.resource_busy = realtime
    router = APIRouter(prefix="/resources", dependencies=[Depends(owner), Depends(private)])

    @router.get("")
    def status():
        with db.sessions() as s:
            summary = snapshot(s)
            summary["devices"] = [{"name": view(row)["name"], "id": row.id}
                                  for row in peer_tasks.paired(s)] if summary["peers"] else []
            summary["installations"] = [resource_install.public(row) for row in s.scalars(
                _rows("resource_install").limit(5))]
            return summary

    @router.post("/research")
    async def research():
        # The user explicitly requests this fixed public search. No filenames,
        # downloaded code, auth grants, or run actions come from the results.
        response = await web_search.search("FFmpeg macOS download official")
        rows = [{"title": entry["title"], "url": entry["url"]}
                for entry in response["results"]]
        return {"results": rows, "installable": False, "source": "search_only"}

    resource_install.register(router, db, realtime)
    peer_tasks.register(app, router, db, realtime)
    api.include_router(router)
