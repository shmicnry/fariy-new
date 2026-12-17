"""Owner controls. No clients can submit code, paths, grades or release receipts."""
import json
import logging
import platform
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from . import capability_center, growth, outlook
from .home_storage import FairyHome
from .home_routes import private
from .store import Record


class GrowthRevision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0, strict=True)


class GrowthMode(GrowthRevision):
    mode: Literal["observe", "review", "auto", "off"]


class ReadingPreference(GrowthRevision):
    news_enabled: StrictBool


def capabilities(db, state_dir, actions=None):
    from .home_continuity import worker_summary

    worker = worker_summary(state_dir)
    ready = worker["status"] == "running"
    # The chat path has already sampled live status. Private journal exports
    # have no chat client, so build the same read-only view on demand.
    view = actions if isinstance(actions, capability_center.Snapshot) else capability_center.snapshot(
        db, actions or {}, worker_ready=ready,
    )
    result = []

    def item(key, label, available, detail):
        result.append(dict(key=key, label=label, available=bool(available), detail=detail))

    def config(s, kind):
        data = s.scalar(select(Record.payload).where(
            Record.scope == "owner", Record.kind == kind, Record.status == "active"))
        return json.loads(data) if data else {}

    item("cards", "卡片", True, "便笺、待办、提醒、纪念日和事项确认。")
    item("reminders", "定时提醒", *view.status["reminders"])
    item("location", "手机定位", "location" in view, view["location"])
    item("weather", "城市天气", "weather" in view, view["weather"])
    item("worker", "后台投递和试验", ready, worker["advice"])
    item("initiative", "主动联系", *view.status["initiative"])
    item("briefings", "每日简报投递", *view.status["briefings"])
    item("knowledge", "知识库聊天查询", *view.status["knowledge"])
    with db.sessions() as s:
        model = config(s, "model_config").get("ollama_model")
        mac = config(s, "config")
        mode, _ = growth.settings(s)
    item("local_model", "本地对话模型配置", model, "已配置，运行情况以调用结果为准。" if model else "未配置本地对话模型。")
    item("desktop", "桌面操作配置", platform.system() == "Darwin" and mac.get("mac_execute"),
         "仅限已授权的应用，实际操作还需核对系统权限。")
    if mode == "off":
        rules = "成长已关闭，暂停规则试验。"
    elif not ready:
        rules = "暂时无法确认后台运行正常，规则试验可能延后。"
    else:
        rules = "每轮最多一条，24 小时最多 8 次。通用代码草稿不会自动执行。"
    item("rules", "提醒规则试验", ready and mode != "off", rules)
    if actions is not None:
        for key, label in (("voice", "语音回复"), ("voice_call", "语音通话"), ("video_call", "视频通话"),
                           ("learning", "自主学习"), ("documents", "文档阅读"), ("search", "联网查询")):
            item(key, label, key in actions, capability_center.answer(view, key))
    return result


def refresh_outlook(db, state_dir):
    from . import growth_storage

    try:
        growth_storage.sync(db, state_dir, outlook_only=True)
    except OSError as error:
        # The durable preference has already changed. The worker retries the private view.
        logging.getLogger(__name__).warning("Outlook sync failed: %s", type(error).__name__)


def register(api, db, file_owner, state_dir, actions):
    routes = APIRouter(prefix="/evolution/growth", dependencies=[Depends(file_owner), Depends(private)])

    @routes.get("")
    def growth_status():
        path = "workspace/evolution" if FairyHome(state_dir).v12 else "fairy/evolution"
        return dict(**growth.snapshot(db), capabilities=capabilities(db, state_dir, actions()), storage=path,
                    outlook=outlook.overview(db))

    @routes.post("/outlook")
    def growth_outlook(body: ReadingPreference):
        with db.tx() as s:
            outlook.configure(db, s, body.news_enabled, body.revision)
        if not body.news_enabled:
            refresh_outlook(db, state_dir)
        return {"ok": True}

    @routes.post("/mode")
    def growth_mode(body: GrowthMode):
        with db.tx() as s:
            growth.set_mode(db, s, body.mode, body.revision)
        if body.mode == "off":
            refresh_outlook(db, state_dir)
        return {"ok": True}

    @routes.post("/{task_id}/{action}")
    def growth_action(task_id: UUID, action: Literal["test", "approve", "rollback", "reject"], body: GrowthRevision):
        growth.change(db, str(task_id), action, body.revision)
        return {"ok": True}

    api.include_router(routes)
