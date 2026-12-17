"""Owner chat checks. A model answer alone never authorizes a write."""
from datetime import datetime
import json
import re

from sqlalchemy import select

from . import expression as feedback_text
from . import action_check, chat_schedule, growth, growth_lab
from .store import Record

_INTENT = re.compile(r"提醒我|喊我|叫我|通知我|闹钟|(?:设置?|建|添加)(?:一?[个条])?提醒|定时提醒|主动发消息|提醒功能|帮我记.*待办")
_QUESTION = re.compile(r"(?:你|fairy)?(?:能不能|能|会不会|会|可以|怎么|如何)?(?:自己|自我|自主)?"
                       r"(?:进化|成长|改进自己|修改(?:自己的)?(?:底层)?代码|修复自己的问题)(?:了|吗|么|呢)?[？?。！!]*", re.I)


def growth_answer(db, text):
    if not _QUESTION.fullmatch(text.strip()):
        return
    with db.sessions() as s:
        mode, _ = growth.settings(s)
    description = {
        "review": "审核模式。我会尝试生成规则并测试，等你采纳后才启用。",
        "observe": "观察模式。我只记录新问题，等你发起试验。",
        "auto": "自动模式。部分单次提醒说法和本地回答提示通过检查后可以自动启用。",
        "off": "关闭状态。不会记录新问题或启用规则。",
    }
    return ("目前是" + description[mode] +
            "我能核对能力误答、漏办和时间错配，其他代码改动只生成供人审查的草稿。你可以在「成长与进化」查看记录和回退规则。")


def needs_receipt(words):
    return bool(_INTENT.search(words))


def guard(words, reply, *, metadata=None, capabilities=None):
    decision = action_check.classify(words, reply)
    if not decision:
        return reply, None
    kind, feature = decision
    corrected = action_check.correction(feature, capabilities or {})
    if metadata is None:
        return corrected, "missing_receipt"
    metadata.update(action_check=kind, action_feature=feature)
    issue = {"denial": "false_denial", "unsupported_claim": "unverified_action",
             "misunderstood": "plan_mismatch", "unhandled": "missed_action"}[kind]
    return corrected, issue


def unresolved(words):
    if not 0 < len(words) <= 300 or re.search(r"[？“”]|不会|不想|他会|她会|不用|不必|无需|别再", words):
        return False
    if chat_schedule._UNSAFE.search(words):
        return False
    return bool(re.match(r"^(?:请|麻烦)?(?:你)?(?:给我|帮我)?设(?:置)?(?:一?[个条])?(?:定时)?提醒", words)
                or re.search(r"[,，。；;]\s*(?:到点|到时|到时候|请|记得|别忘了)?"
                             r"(?:提醒我|通知我|叫我一声|喊我一下)(?:一下|一声)?[。！!]*$", words))


class _Preview:
    """Read a proposed card from the actual parser without committing a turn."""
    def finish_turn(self, turn_id, **result):
        return result


def try_rule(service, turn, words, timezone_name):
    alias = growth_lab.detect(words)
    if not alias:
        return
    normalized = growth_lab.normalize(words, alias)
    proposal = chat_schedule.answer_if_requested(_Preview(), turn, normalized, timezone_name)
    reminder = (proposal or {}).get("reminder", {})
    if reminder.get("state") != "created" or reminder.get("subtype") != "reminder":
        return service.finish_turn(turn["id"], text=(proposal or {}).get("text") or
                                   feedback_text.SCHEDULE,
                                   reminder=reminder or {"state": "needs_clarification"},
                                   metadata={"provider": "reminders", "cloud_used": False})
    return service.finish_turn(turn["id"], **proposal, growth_alias=alias,
                               metadata={"provider": "reminders", "cloud_used": False})


def authorize(db, s, alias, text, reminder):
    row = growth.active(db, s, alias)
    if row:
        return text, reminder, (row.id, row.revision)
    growth.record(db, s, alias)
    stamp, title = reminder["remind_at"], reminder["title"]
    reply = (f"是要我在 {datetime.fromisoformat(stamp):%m月%d日 %H:%M} 提醒你「{title}」吗？"
             "还没设置。回复「确认」就可以了。")
    draft = dict(state="pending", subtype="schedule", target="reminder",
                 schedule=[[title, stamp]], timezone=reminder["timezone"])
    return reply, draft, None


class InvalidCardReceipt(Exception):
    def __init__(self, rule):
        self.rule = rule
        super().__init__("invalid_card_receipt")


def verify_cards(s, receipt, expected, rule):
    """Check persisted identities, times and contents, including all members of a batch."""
    refs = receipt.get("items", [receipt])
    ids = {ref.get("card_id") for ref in refs}
    if not ids or None in ids or len(ids) != len(refs) or len(refs) != len(expected):
        raise InvalidCardReceipt(rule)
    rows = s.execute(select(Record.id, Record.payload, Record.revision).where(
        Record.id.in_(ids), Record.scope == "owner", Record.kind == "card", Record.status == "active"))
    saved = {rid: (json.loads(payload), revision) for rid, payload, revision in rows}
    for ref, (title, stamp) in zip(refs, expected):
        item, revision = saved.get(ref["card_id"], ({}, None))
        if (not item or revision != ref["card_revision"] or item["title"] != title[:160]
                or item["remind_at"] != stamp or item["subtype"] != ref.get("subtype", "reminder")
                or item["action_authority"] is not False):
            raise InvalidCardReceipt(rule)
