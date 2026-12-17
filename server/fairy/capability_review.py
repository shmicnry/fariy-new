"""Owner controls reuse the same grants and revisions as the worker and chat."""
from typing import Literal

from fastapi import Depends
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import select

from . import capability_center, desktop_control, growth_api, initiative, outlook
from .home_routes import private
from .service import fail
from .store import Record, now


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: Literal["desktop", "learning", "initiative", "briefings"]
    enabled: StrictBool
    revision: int = Field(strict=True, ge=0)


# Labels identify the exact permission. A subscription and an OS grant have separate owners.
_CONTROLS = {
    "desktop": ("恢复桌面协作", "立即接管 Mac", "恢复只开放原有授权范围，不重放旧操作。接管会暂停桌面任务并撤销排队中的授权。"),
    "initiative": ("允许主动联系", "暂停主动联系", "保留静默时间和联系额度。暂停也会阻止主动投递简报，不影响已设的提醒。"),
    "learning": ("允许自主反思", "暂停自主反思", "影响后台学习、反思和公开阅读。不会修改已有记忆或进化模式。"),
    "briefings": ("允许公开新闻阅读", "关闭公开新闻阅读", "关闭会清空新闻记录与相关方向，同时取消每日简报、移除已保存的简报城市。重新开启不会自动恢复。"),
}
_PREFS = {"initiative": "enabled", "learning": "reflection_enabled"}


def _controls(s):
    prefs, rev = initiative.preference_state(s)
    paused, version = desktop_control.state(s)
    # Do not bring articles, preferences about specific topics, or credentials into the view.
    data = initiative.DATA
    # A new or edited subscription must invalidate an earlier confirmation sheet.
    news = s.execute(select(data["news_enabled"].as_boolean(), Record.revision).where(
        Record.scope == outlook._SCOPE, Record.kind == outlook._KIND)).one_or_none()
    return {
        **{k: (bool(prefs[field]), rev) for k, field in _PREFS.items()},
        "desktop": (not paused, version),
        "briefings": (bool(news and news[0]), news[1] if news else 0),
    }


def _change(service, body, token):
    db = service.db
    request = {"capability_decision": body.model_dump()}
    with db.tx() as s:
        if service.replay(s, token, request) is not None:
            return False
        current, revision = _controls(s)[body.key]
        if revision != body.revision:
            fail(409, "revision_conflict")
        if current != body.enabled:
            if body.key == "desktop":
                desktop_control.set_paused(db, s, not body.enabled, revision)
            elif body.key == "briefings":
                preference = outlook._data(outlook._row(s)).get("revision", 0)
                outlook.configure(db, s, body.enabled, preference)
            else:
                initiative._set(db, s, {_PREFS[body.key]: body.enabled})
        service.remember_result(s, token, request, {"accepted": True})
        return body.key == "briefings" and current and not body.enabled


def _explain(item, actions, controls):
    key = item["key"]
    available = key in actions and (key not in actions.status or actions.status[key].available)
    evidence = list(actions.checks.get(key, ()))
    if key in controls:
        enabled, revision = controls[key]
        enable, disable, notice = _CONTROLS[key]
        if key == "briefings" and not enabled:
            notice = "允许从已授权的公开来源读取新闻标题和部分正文。不创建或恢复简报订阅，也不自动保存城市。"
        item["control"] = dict(enabled=enabled, revision=revision, enable_label=enable,
                               disable_label=disable, notice=notice)
        evidence.append(("当前允许" if enabled else "当前暂停") + {
            "desktop": "原授权范围内的协作", "initiative": "主动联系",
            "learning": "自主反思", "briefings": "公开新闻阅读",
        }[key])
    if key in ("initiative", "briefings", "reminders", "learning"):
        evidence.append("后台进程运行中" if actions.worker_ready else "后台心跳未确认")
        if not actions.worker_ready and available:
            item["state"] = "可建卡" if key == "reminders" else "等待后台"
    if key in ("voice_call", "video_call", "voice"):
        evidence.extend(actions.checks["speech"])
    if key == "location":
        item["state"] = "由手机核实"
        evidence.append("本次核查没有请求位置，按次分享不会开放后台定位")
    elif key == "weather":
        evidence.append("已注册城市天气查询，未向外部请求数据")
    elif key == "desktop" and not controls[key][0]:
        item["state"] = "已接管"
    elif key in ("learning", "initiative") and not controls[key][0]:
        item["state"] = "已暂停"
    if not available:
        step = "核对上方条件后重新检查"
    else:
        step = "使用时再次检查执行条件"
    if key == "desktop" and available:
        step = "操作前还会检查目标应用、窗口和本次授权"
    elif key == "location":
        step = "在 iPhone 查看定位权限，按次提供所需位置"
    elif key == "weather":
        step = "直接提供城市即可查询，无需定位"
    elif key in ("voice_call", "video_call") and available:
        step = "通话前在手机核对麦克风" + ("和摄像头" if key == "video_call" else "") + "权限"
    elif key == "briefings":
        step = "核对新闻阅读与主动联系，订阅时间和城市另行确认"
    elif key == "desktop" and not controls[key][0]:
        step = "恢复后仍需按应用授权"
    elif key in ("learning", "reminders") and available and not actions.worker_ready:
        step = "检查后台运行状态，恢复心跳后再核对进度"
    elif key == "initiative" and controls[key][0]:
        step = "发送前会再核对静默时段、联系额度和后台状态"
    item.update(evidence=evidence or ["已核对当前配置" if available else "未满足当前运行条件"], next_step=step)


def register(api, service, owner, key, actions, state_dir):
    db = service.db
    deps = [Depends(owner), Depends(private)]

    def review():
        # The bridge can take time. Never hold a writer lock during a device probe.
        for _ in range(2):
            with db.sessions() as s:
                controls = _controls(s)
            snapshot = actions()
            with db.sessions() as s:
                if controls == _controls(s):
                    items = capability_center.directory(snapshot)
                    for item in items:
                        _explain(item, snapshot, controls)
                    return {"checked_at": now(), "items": items}
        fail(409, "revision_conflict")

    @api.get("/cognition/capabilities", dependencies=deps)
    def capabilities():
        return review()

    @api.post("/cognition/capabilities", dependencies=deps)
    def manage(body: Decision, token=Depends(key)):
        if _change(service, body, token):
            growth_api.refresh_outlook(db, state_dir)
        return review()
