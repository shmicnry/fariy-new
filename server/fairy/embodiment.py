"""Owner-only continuity. Live sensor state is never an authorization record."""
import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
import subprocess
from typing import Literal
from uuid import uuid4

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.orm import object_session

from . import home_policy
from .service import fail
from .store import Record, view


def host_id():
    try:
        return home_policy.machine_id()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def authority(s):
    return s.scalar(select(Record).where(Record.scope == "runtime", Record.kind == "fairy_host"))


def database_id(s):
    """Bind logical backups to the original authority. No system identifier in the public projection."""
    import hashlib
    conn = s.connection()
    if "fairy_database" not in conn.info:
        raw = conn.scalar(text("""
            SELECT concat_ws('/', CASE WHEN has_function_privilege('pg_control_system()', 'EXECUTE')
                THEN (pg_control_system()).system_identifier::text ELSE inet_server_addr()::text END,
                (SELECT oid::text FROM pg_database WHERE datname=current_database()),
                current_schema()::regnamespace::oid::text)
        """))
        conn.info["fairy_database"] = hashlib.sha256(raw.encode()).hexdigest()
    return conn.info["fairy_database"]


def bind(db):
    """Enrol once under the same lock as the worker. Never bind to a missing ID."""
    with db.tx() as s:
        row = authority(s)
        host = host_id()
        if not row and host:
            prior = s.scalar(select(Record).filter_by(scope="owner", kind="home_preferences", status="active"))
            original = view(prior).get("host") if prior else None
            if original:
                from .home import host_active
                if host_active(s):
                    original = host
            row = db.add(s, "runtime", "fairy_host", {
                "host": original or host, "identity": uuid4().hex, "epoch": 1, "database": database_id(s),
            })
        active = bool(row and matches(row))
    db.guard_host = require_active
    db.standby = not active
    return active


def matches(row):
    host = host_id()
    return bool(host and row and row.status == "active" and host == view(row)["host"]
                and database_id(object_session(row)) == view(row).get("database"))


def require_active(s):
    row = authority(s)
    if not matches(row):
        fail(409, "host_read_only")
    return view(row)["epoch"]


class Item(BaseModel):
    id: str
    revision: int
    title: str
    detail: str
    state: str


class Body(BaseModel):
    identity: str
    host: str
    state: str
    health: str
    senses: list[str]
    tools: list[str]
    goals: list[Item]
    experiences: list[Item]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    revision: int = Field(gt=0)
    action: Literal["confirm", "forget", "cancel"]
    title: str | None = Field(default=None, min_length=1, max_length=300)


def _review_allowed(s):
    cfg = s.scalar(select(Record).filter_by(scope="owner",kind="model_config"))
    if not cfg or view(cfg).get("memory_mode") != "review":
        fail(403, "memory_review_disabled")


def expire_drafts(db):
    cutoff = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    with db.tx() as s:
        for row in s.scalars(_scenes("pending").where(Record.created_at < cutoff)):
            row.status, row.payload = "deleted", "{}"
            row.revision += 1


def propose(db, summary, source):
    text = summary.strip()[:300]
    if not text:
        fail(422, "empty_scene")
    with db.tx() as s:
        require_active(s)
        _review_allowed(s)
        for row in s.scalars(_scenes("pending")):
            if expired(row):
                row.status, row.payload = "deleted", "{}"
            elif view(row)["title"] == text and view(row)["source"] == source:
                return row.id
        return db.add(s, "owner", "shared_scene", dict(title=text, source=source), "pending").id


def _scenes(*states):
    return select(Record).where(Record.scope == "owner", Record.kind == "shared_scene",
                                Record.status.in_(states)).order_by(Record.created_at.desc())


def expired(row):
    return row.status == "pending" and datetime.now(UTC) - datetime.fromisoformat(row.created_at) > timedelta(days=1)


def scene_item(row):
    data = view(row)
    return dict(id=row.id, revision=row.revision, title=data["title"],
                detail=data["source"] + " · " + row.created_at[:10] + " UTC",
                state="已确认" if row.status == "active" else "待确认")


def register(api, owner, service):
    @api.post("/cognition/continuity/{id}", dependencies=[Depends(owner)])
    def continuity(id: str, body: Change):
        with service.db.tx() as s:
            if body.action == "cancel":
                from .continuity import cancel
                cancel(service, s, id, body.revision)
                return {"ok": True}
            row = service.get(s, id, "shared_scene")
            if row.revision != body.revision or row.status not in ("pending", "active") or expired(row):
                fail(409, "scene_changed")
            data = view(row)
            # Invalidate dependent turns and derived memories, including cached replies.
            if row.status == "active" or body.action == "forget":
                service._invalidate(s, id, row.revision)
            else:
                row.revision += 1
            if body.action == "confirm":
                _review_allowed(s)
                row.status = "active"
                row.payload = json.dumps(dict(title=body.title or data["title"], source=data["source"]),
                                         ensure_ascii=False)
            service.db.emit(s, "owner", "scene.changed", {"id": id, "revision": row.revision})
        return {"ok": True}


def project(service, duplex, root, bridge):
    senses = [session.scene.description() for session in tuple(duplex.sessions)
              if session.camera_enabled and not session.closed]
    if not senses:
        senses.append("没有正在共享的通话镜头")
    try:
        info = home_policy.resources(Path(root))
        host = f"{info['system']} · {info['architecture']} · {info['cores']} 核"
        health = f"可用内存 {info['memory_mib']} MiB · 可用磁盘 {info['free_mib']} MiB"
    except (OSError, ValueError, StopIteration):
        host, health = "当前主机", "资源状态未知"
    with service.db.sessions() as s:
        row = authority(s)
        identity = "Fairy · " + view(row)["identity"][:10] if row else "身份待核对"
        host += " · " + (host_id() or "主机未识别")[:8]
        state = "运行中" if matches(row) else "只读核对"
        experiences = [scene_item(r) for r in s.scalars(_scenes("pending", "active").limit(50))
                       if not expired(r)] if state == "运行中" else []
        from . import continuity
        goals = continuity.project(s) if state == "运行中" else []
        from . import resource_tools
        resources = resource_tools.snapshot(s)
        tools = [resources["summary"], *resources["tools"], *resources["skills"]]
    apps = bridge.applications()
    tools.append(f"发现 {len(apps['applications'])} 个应用，已配置 {apps['allowlist_count']} 项启动许可")
    return dict(identity=identity, host=host, health=health, state=state, senses=senses,
                tools=tools, goals=goals, experiences=experiences)


def _external_status(db):
    from . import desktop_control, mac_bridge_camera

    with db.sessions() as s:
        paused, revision = desktop_control.state(s)
    if paused:
        return "Mac 操作已暂停，请先在桌面控制中恢复。"
    state = mac_bridge_camera.inventory()
    with db.sessions() as s:
        if desktop_control.state(s) != (False, revision):
            return "Mac 控制状态刚有变化，请重新核对。"
    if not state["supported"]:
        return "暂时无法核实 Mac 外接镜头，请检查桌面桥接。"
    if state["permission"] == "restricted":
        return "Mac 的相机权限受到限制。"
    if state["permission"] != "granted":
        return "请在 Mac 系统设置的隐私与安全性中核对相机授权。"
    if not state["cameras"]:
        return "目前没有发现可用的 Mac 外接摄像头。"
    return f"Mac 已允许相机访问，发现 {len(state['cameras'])} 台外接摄像头。"


async def answer(service, turn, words, project_body, actions):
    phrase = re.sub(r"[，。！？、,?！!\s]", "", words)
    refs = {}
    if re.fullmatch(r"(?:告诉我)?你(?:现在|当前)?(?:在哪台机器上|在哪台电脑上|的身体是什么|能看见什么|能看到什么|能用什么软件|的主机状态怎么样|的身体怎么样|有哪些感官|在哪台主机上运行)", phrase):
        data = await asyncio.to_thread(project_body)
        reply = "我的当前主机是 " + data["host"] + "，" + data["state"] + "。" + "。".join(
            [data["health"], *data["senses"], *data["tools"]]) + "。"
    elif (len(phrase) <= 42 and re.fullmatch(r"(?:你|请问你|那你)(?:现在|到底|能|可以|能不能|会|有没有|支持|是不是|能否).*(?:镜头|摄像头|陪看|陪我看|屏幕).{0,10}", phrase)
          and not re.search("提醒|订阅|帮我|给我|打开|开始|翻译|记录|取消|不要", phrase)):
        body = await asyncio.to_thread(project_body)
        facts = list(body["senses"])
        if re.search(r"外接|外置|Mac|主机|你那边", phrase, re.I):
            facts.append(await asyncio.to_thread(_external_status, service.db))
            facts.append("取画面要在识海单独选设备并在 Mac 确认一次。")
        elif "屏幕" in phrase:
            facts.append((await asyncio.to_thread(actions))["desktop"])
        else:
            available = await asyncio.to_thread(actions)
            if "voice_call" in available and "video_call" in available:
                facts.append("视频通话里，你打开镜头后我会陪你看，看到新细节也会适时主动交流。关镜头就停止共享。需要镜头授权和本地视觉模型。")
            else:
                facts.append("暂时无法开启实时陪看，请先核实本地语音识别与朗读配置。")
        reply = "".join(fact.rstrip("。") + "。" for fact in facts) + "没有为这个问题取画面。"
    elif re.fullmatch(r"(?:你)?(?:还记得|回忆一下|查看|查询|我们|那天).{0,28}(?:共同经历|一起看过的|书店|通过手机给你看|视频里看).{0,18}", phrase):
        with service.db.sessions() as s:
            rows = list(s.scalars(_scenes("active").limit(40)))
            if "书" in phrase:
                rows = [row for row in rows if re.search("书|《", view(row)["title"])]
            refs = {r.id: r.revision for r in rows[:3]}
            reply = "我没有找到你确认过的相关共同经历。"
            if refs:
                reply = "我查到你确认过的记录。\n" + "\n".join(
                    scene_item(r)["detail"] + " · " + view(r)["title"] for r in rows[:3])
    else:
        return
    return service.finish_turn(turn["id"], text=reply, metadata={"provider":"embodiment","cloud_used":False},
                               snapshot=refs)
