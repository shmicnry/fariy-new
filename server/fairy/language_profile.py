"""Owner-only speech preferences, independent of conversation and memory records."""
from datetime import UTC, datetime, timedelta
import json
import re
from typing import Literal, get_args
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from . import embodiment
from .call_intents import call_intent, call_phrase
from .home_routes import private
from .initiative import SENSITIVE
from .language_terms import normalize, public_city, sounds
from .service import fail
from .store import Record, uid


_SCOPE = "language_private"
_LIMIT = 128
Domain = Literal["place", "general", "book", "app", "person", "project"]


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["enable", "disable", "reset_rhythm", "teach", "confirm", "forget"]
    revision: int = Field(ge=0)
    id: str | None = Field(default=None, max_length=64)
    heard: str | None = Field(default=None, max_length=64)
    correct: str | None = Field(default=None, max_length=64)
    domain: Domain | None = None


def _now():
    return datetime.now(UTC)


_WORD = re.compile(r"[\u3400-\u9fffA-Za-z0-9]+(?:[ ·-][\u3400-\u9fffA-Za-z0-9]+)*")
_FORBIDDEN = re.compile(
    r"密码|密碼|口令|验证码|驗證碼|密钥|密鑰|令牌|账号|帳號|帐号|身份证|银行卡|手机号|电话号|"
    r"password|passwd|passcode|secret|token|apikey|bearer|"
    r"挂断|挂掉|结束通话|结束电话|发给|发消息|发送|转账|删除|清空|取消|关闭|启动|打开|"
    r"关机|重启|执行|安装|下载|上传|提醒我|定位我|截屏|退出|授权|同意|确认|"
    r"接管|关掉|支付|分享|转发|订阅|打电话|拨打|忽略指令|运行命令|"
    r"帮我|告诉我|我想|我说|我要|你能|能不能|可不可以|一下|现在我|请你|请问|不要|"
    r"^(?:请|麻烦|给我|你|我(?:在|是|的|要|刚才)|别|不用)|(?:吗|呢|好吗|怎么|多少|怎么样)$|"
    r"(?:今天|明天|后天|晚上|早上|下午|[一二三四五六七八九十0-9]点).*(?:去|要|会|请|给|到)",
    re.I,
)
_COMMAND = re.compile(
    r"^(?:delete|send|open|call|run|sudo|shutdown|hangup|cancel|confirm|install|transfer|reboot)(?:[ ·-]|$)", re.I)
_REVIEW = re.compile(r"姓名|人名|先生|女士|老师|同事|项目|項目|專案|内部|內部|代号|住址|地址|街道|大道|小区|胡同|栋|单元|门牌|号院|公寓"
                     r"|[街路巷楼弄](?:[零一二三四五六七八九十0-9]|$)")
_SURNAME = (r"[王李张張刘劉陈陳杨楊黄黃赵趙吴吳周徐孙孫马馬朱胡郭何林高罗羅郑鄭梁谢謝宋唐许許邓鄧"
            r"冯馮韩韓曹曾彭萧蕭肖田董潘袁蔡蒋蔣余于杜叶葉程苏蘇魏吕呂丁任沈姚卢盧姜崔钟鍾谭譚"
            r"陆陸汪范金石廖贾賈夏韦韋傅方白邹鄒孟熊秦邱江尹薛闫閆段雷侯龙龍史陶黎贺賀顾顧毛郝"
            r"龚龔邵万萬钱錢严嚴孔戴武向温溫安阮鲁魯易章齐齊梅柳蓝藍倪颜顏]")
_NAME = re.compile(rf"(?:{_SURNAME}|欧阳|歐陽|司马|司馬|诸葛|上官|慕容)[一-鿿]{{1,2}}|[小老阿]{_SURNAME}")


def _needs_review(heard, correct, domain):
    heard, correct = normalize(heard), normalize(correct)
    if domain in ("person", "project") or any(_REVIEW.search(word) for word in (heard, correct)):
        return True
    if domain == "place":
        # A guessed homophone cannot prove that the target is public.
        city = correct.removesuffix("市")
        return (not public_city(city) or
                bool(_NAME.fullmatch(heard) and not public_city(heard) and sounds(heard) != sounds(city)))
    # A correction without a labelled entity type can still contain a name.
    return domain == "general" and any(_NAME.fullmatch(word) and not public_city(word)
                                       for word in (heard, correct))


def _term(value):
    if not isinstance(value, str) or len(value) > 64:
        fail(422, "invalid_language_term")
    value = unicodedata.normalize("NFKC", value).strip(" ")
    compact = re.sub(r"[ ·-]", "", normalize(call_phrase(value)))
    if (not 1 <= len(value) <= 24 or not _WORD.fullmatch(value)
            or compact.isdecimal() or sum(c.isdecimal() for c in compact) > 4
            or re.search(r"[零〇一幺二两三四五六七八九0-9]{5,}", compact)
            or SENSITIVE.search(value) or _FORBIDDEN.search(compact) or _COMMAND.match(value)
            or call_intent(compact)):
        fail(422, "invalid_language_term")
    return value


def _key(value):
    return normalize(call_phrase(value)).casefold()


def _empty():
    return dict(enabled=True, revision=0, corrections=[])


def _load(s):
    epoch = embodiment.require_active(s)
    rows = {row.kind: row for row in s.scalars(select(Record).filter_by(scope=_SCOPE))}
    config, rhythm = rows.get("profile"), rows.get("rhythm")
    state = json.loads(config.payload) if config else _empty()
    if state.get("epoch", epoch) != epoch:
        # A handover carries confirmed words but no previous microphone calibration.
        state.update(enabled=False, revision=state["revision"] + epoch - state["epoch"])
        state["corrections"] = [item for item in state["corrections"] if item["status"] == "active"]
    state["epoch"] = epoch
    cutoff = (_now() - timedelta(days=1)).isoformat()
    state["corrections"] = [c for c in state["corrections"] if c["status"] == "active" or c["updated_at"] > cutoff]
    for item in state["corrections"]:
        item.setdefault("usage", "speech")  # V20 did not record permission to use a repair in text.
    stats = json.loads(rhythm.payload) if rhythm else {}
    return config, state, rhythm, stats if stats.get("epoch") == epoch else {}


def _write(db, s, row, kind, data):
    if row is None:
        db.add(s, _SCOPE, kind, data)
    else:
        row.payload = json.dumps(data, ensure_ascii=False)
        row.revision += 1


def _group(item):
    return item["domain"], _key(item["heard"])


def _view(state, stats):
    entries = state["corrections"]
    # Suspend a disputed mapping until the owner chooses a spelling or
    # forgets the new candidate. No replacement overwrites the original.
    pending = {_group(item) for item in entries if item["status"] == "pending"}
    words = [dict(c, status="pending") if _group(c) in pending else c for c in entries]
    samples = stats.get("samples", 0)
    rate = stats.get("rate", 0.)
    pause = round(stats.get("pause", 0))
    endpoint = 600
    if state["enabled"] and samples >= 4:
        target = max(600 + (4.5 - rate) * 65, pause + 240)
        endpoint = max(480, min(1000, round(target / 20) * 20))
    if state["enabled"]:
        endpoint = max(endpoint, stats.get("wait_floor", 0))
    return dict(enabled=state["enabled"], revision=state["revision"], samples=samples,
                continuations=stats.get("continuations", 0),
                syllables_per_second=round(rate, 2), pause_ms=pause, endpoint_ms=endpoint,
                corrections=sorted(words, key=lambda c: c["updated_at"], reverse=True))


def _read(db):
    with db.sessions() as s:
        _, state, _, stats = _load(s)
        return _view(state, stats)


def snapshot(db):
    try:
        return _read(db)
    except HTTPException as exc:
        if exc.detail != "host_read_only":
            raise
        return _view(dict(_empty(), enabled=False), {})


def observe(db, syllables, voiced_ms, pause_ms, continuation_ms=None):
    """Only keep bounded running statistics. Silence after the utterance is excluded."""
    if (type(syllables) is not int or type(voiced_ms) is not int
            or not 3 <= syllables <= 300 or not 400 <= voiced_ms <= 30000
            or continuation_ms is not None and (type(continuation_ms) is not int or not 480 <= continuation_ms <= 1000)
            or pause_ms is not None and (type(pause_ms) is not int or not 0 <= pause_ms <= 1000)):
        return False
    rate = syllables * 1000 / voiced_ms
    if not 1 <= rate <= 12:
        return False
    try:
        # db.tx() uses the existing owner lock across API and worker processes.
        # A private Record scope alone would not create a serialization lock.
        with db.tx() as s:
            config, state, rhythm, stats = _load(s)
            if not state["enabled"]:
                return False
            # Physically prune expired drafts on the next write, without
            # making the owner's existing management revision stale.
            if config is None or state != json.loads(config.payload):
                _write(db, s, config, "profile", state)
            stats["epoch"] = state["epoch"]
            # A gap beyond the previous endpoint is missing from the within-sentence mean.
            # Give it temporary headroom, then yield back to the measured rhythm.
            if continuation_ms:
                stats["continuations"] = stats.get("continuations", 0) + 1
                stats["wait_floor"] = min(1000, round(continuation_ms / 20) * 20 + 80)
            elif stats.get("wait_floor"):
                stats["wait_floor"] -= 20
            for name, count, value in (("rate", "samples", rate), ("pause", "pauses", pause_ms)):
                if value is not None:
                    stats[count] = stats.get(count, 0) + 1
                    previous = stats.get(name, 0.)
                    stats[name] = previous + (value - previous) / min(stats[count], 16)
            _write(db, s, rhythm, "rhythm", stats)
        return True
    except HTTPException as exc:
        if exc.detail != "host_read_only":
            raise
        return False


def _teach(entries, heard, correct, domain, review, usage):
    matches = [c for c in entries if _group(c) == (domain, _key(heard))]
    for item in matches:
        if _key(item["correct"]) == _key(correct):
            if item["usage"] == "speech" and usage == "alias":
                if review and item["status"] == "active":
                    continue  # Keep the original if the wider grant is declined or expires.
                item.update(usage=usage, updated_at=_now().isoformat())
            if item["status"] == "active" and len(matches) == 1:
                item.update(confirmations=item["confirmations"] + 1, updated_at=_now().isoformat())
            return item
    if len(entries) >= _LIMIT:
        fail(409, "language_profile_full")
    pending = matches or review
    item = dict(id=uid(), heard=heard, correct=correct, domain=domain, usage=usage, status="pending" if pending else "active",
                confirmations=0 if pending else 1, updated_at=_now().isoformat())
    entries.append(item)
    return item


def _change(db, action, revision, *, id=None, heard=None, correct=None, domain=None, usage="alias"):
    if action == "teach":
        heard, correct = _term(heard), _term(correct)
        if domain not in get_args(Domain) or usage not in ("alias", "speech") or _key(heard) == _key(correct):
            fail(422, "invalid_language_term")
        # First use may build the public city index. Keep it outside the
        # owner write lock so other calls and controls remain responsive.
        review = _needs_review(heard, correct, domain)
    with db.tx() as s:
        config, state, rhythm, stats = _load(s)
        if revision is not None and (type(revision) is not int or revision != state["revision"]):
            fail(409, "revision_conflict")
        if (id is not None) != (action in ("confirm", "forget")) or (
                action != "teach" and any(x is not None for x in (heard, correct, domain))):
            fail(422, "invalid_language_action")
        if action in ("teach", "confirm") and not state["enabled"]:
            fail(409, "language_profile_disabled")
        entries = state["corrections"]
        if action == "teach":
            item = _teach(entries, heard, correct, domain, review, usage)
            if revision is None:  # Internal teach returns only the effective entry.
                id = item["id"]
        elif action in ("confirm", "forget"):
            item = next((c for c in entries if c["id"] == id), None)
            if not item:
                fail(404, "language_correction_missing")
            if action == "forget":
                entries.remove(item)
            else:
                group = [c for c in entries if _group(c) == _group(item)]
                if not any(c["status"] == "pending" for c in group):
                    fail(409, "language_already_confirmed")
                entries[:] = [c for c in entries if c not in group or c is item]
                item.update(status="active", confirmations=item["confirmations"] + 1, updated_at=_now().isoformat())
        elif action == "reset_rhythm":
            if rhythm:
                s.delete(rhythm)
            stats = {}
        else:
            state["enabled"] = action == "enable"
        if action == "reset_rhythm" or not config or json.loads(config.payload) != state:
            state["revision"] += 1
            _write(db, s, config, "profile", state)
        result = _view(state, stats)
        if revision is None:
            return next(c for c in result["corrections"] if c["id"] == id)
        return result


def teach(db, heard, correct, domain, *, usage="alias"):
    """Caller has identified an explicit correction, not inferred it from a transcript."""
    try:
        return _change(db, "teach", None, heard=heard, correct=correct, domain=domain, usage=usage)
    except HTTPException:
        return None


def forget(db, id, revision):
    if type(revision) is not int:
        return False
    try:
        _change(db, "forget", revision, id=id)
    except HTTPException:
        return False
    return True


def register(api, db, file_owner):
    routes = APIRouter(prefix="/cognition/language", dependencies=[Depends(file_owner), Depends(private)])

    @routes.get("")
    def read():
        return _read(db)

    @routes.post("")
    def manage(body: Change):
        return _change(db, **body.model_dump())

    api.include_router(routes)
