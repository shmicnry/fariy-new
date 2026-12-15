"""Short owner interventions, independent of the conversational turn lock."""
from fastapi import HTTPException

from . import desktop_chat, desktop_control, home_tasks, initiative
from .store import Record, view


# Local Whisper may emit traditional Chinese, even with language="zh".
# Keep aliases in the verified call path. Never guess that MIC or MAP means Mac.
_SPOKEN_CHARS = str.maketrans("來電腦進暫當務開預覽狀態後檢視", "来电脑进暂当务开预览状态后检视")


def parse_spoken(text):
    if not text or len(text) > 180:
        return None
    words = text.translate(_SPOKEN_CHARS).replace("电脑", "Mac")
    return desktop_chat.parse(words)


def intervene(db, text, session_id):
    command = parse_spoken(text)
    if not command:
        return None
    if command.op == "resume":
        return "解除 Mac 接管请用文字发送或在网页确认。"
    if command.op == "status":
        with db.sessions() as s:
            return desktop_control.spoken_status(s)
    if command.op == "pause":
        with db.tx() as s:
            return desktop_control.change(db, s, True, desktop_control.state(s)[1])["summary"]
    if command.op not in ("redirect", "stop"):
        return "通话中可以查看进度、暂停或更改当前 Mac 任务。新操作请在聊天里提出并核对授权。"
    try:
        with db.tx() as s:
            return steer(db, s, command, session_id)
    except HTTPException:
        return "请检查当前 Mac 授权。没有改动原任务。"


def steer(db, s, command, session_id):
    # Only this conversation's pending chat requests can be redirected.
    rows = list(s.scalars(home_tasks._tasks().where(
        Record.status.in_(("running", "queued", "awaiting_approval")),
        initiative.DATA["desktop_topic"].astext == session_id,
        initiative.DATA["desktop"].astext == "true",
    ).order_by((Record.status == "running").desc()).limit(2)))
    if not rows or len(rows) != 1 and rows[0].status != "running":
        return "没有改动。当前话题没有唯一可调整的 Mac 任务。"
    row = rows[0]
    receipt = home_tasks._receipt(s, view(row)) if row.status == "running" else None
    if receipt and (receipt.status != "running" or view(receipt).get("desktop_stop")):
        return "原任务已经结束或正在停止。没有改动。"
    if command.op == "redirect":
        reply, task = desktop_chat.enqueue(db, s, command, session_id, allow_grant=False)
        if not task:
            return reply
    if receipt:
        # Keep the in-flight slot until the helper returns. Never retry an
        # ambiguous effect or carry the previous approval to the new target.
        home_tasks.request_stop(db, s, receipt)
        notice = "已请求停止后续动作，已发出的动作可能已生效。"
    else:
        home_tasks._transition(db, s, row, "cancel", "cancelled", approved=False, grant_id=None)
        notice = "已取消原 Mac 任务。"
    return notice + (reply if command.op == "redirect" else "")
