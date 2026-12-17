"""Personal learning is explicit, scoped to the owner and independent of action parsing."""
from __future__ import annotations

from dataclasses import dataclass
import re
import time

from . import language_profile as profiles, language_terms as terms
from .call_intents import call_phrase
from .understanding import city_slot, spoken_city


@dataclass(frozen=True)
class Correction:
    heard: str
    correct: str
    domain: str
    usage: str = "speech"


@dataclass(frozen=True)
class Clarification:
    heard: str
    candidates: tuple[str, ...]
    deadline: float


@dataclass
class Reading:
    reply: str | None = None
    city: tuple | None = None
    hint: tuple | None = None
    clarify: Clarification | None = None


def active(profile, *, spoken=True):
    if not profile["enabled"]:
        return ()
    return [r for r in profile["corrections"]
            if r.get("usage") == "alias" or spoken and (r["status"] == "pending" or terms.weight(r) > 0)]


def read(db):
    if not hasattr(db, "sessions"):
        return dict(enabled=False, corrections=[], endpoint_ms=600)
    return profiles.snapshot(db)


def instruction(text):
    # Only the original owner utterance may teach or revoke. Quotes can wrap the two
    # terms, never the command. Keep English word boundaries in typed corrections.
    if len(text) > 96 or text.rstrip().endswith(("?", "？", "吗", "吗。")):
        return
    body = terms.normalize(text).strip().rstrip("。!！.").replace("，", ",")
    forget = re.fullmatch(r"(?:请)?忘(?:掉|记)(.{1,30}?)(?:这个|这条|的)(?:词汇|词语|说法|纠正|纠错)", body)
    if forget:
        return terms.term(forget[1])
    match = re.fullmatch(
        r"(?:(?:以后|今后)我说(?:的)?|(?:刚才)?你(?:把我说的)?听成(?:了)?)(.{1,30}?),?"
        r"(?:指的就是|指的是|就是指|其实是|我说的是|应该是)(.{1,30})", body)
    if not match:
        return
    heard, correct = (terms.term(w) for w in match.groups())
    domain = terms.domain_for(heard + correct)
    if domain == "general" and terms.public_city(correct.removesuffix("市")):
        domain = "place"
    return Correction(heard, correct, domain, "alias" if body.startswith(("以后", "今后")) else "speech")


def manage(db, instruction, profile=None):
    if isinstance(instruction, str):
        profile = profile or read(db)
        word = terms.normalize(call_phrase(instruction)).casefold()
        matches = [r for r in profile["corrections"]
                   if word in (terms.normalize(call_phrase(r["heard"])).casefold(), terms.normalize(call_phrase(r["correct"])).casefold())]
        if len(matches) != 1:
            return "没找到唯一匹配的词，请在识海的「语言与理解」中选择。"
        if profiles.forget(db, matches[0]["id"], profile["revision"]):
            return "已忘掉这条纠正。"
        return "记录已改变，请在识海里重新核对。"
    if profile and not profile["enabled"]:
        return "语言学习已暂停，这次没有保存。"
    result = profiles.teach(db, instruction.heard, instruction.correct, instruction.domain, usage=instruction.usage)
    if not result:
        return "这次没有保存，请检查学习开关，或在识海中只填两个词。"
    if result["status"] == "pending":
        return "这条纠正需要你在识海的「语言与理解」里单独确认，暂时不会使用。"
    return "记住了，通话时我会参考这次纠正。" if result["usage"] == "speech" else "记住了，聊天和通话时都会参考。"


_REPAIR = re.compile(r"(?:刚才)?你听错了[,，]?(?:我说的是|我刚才说的是)([^,，]{1,24})")


def _confirmed(phrase, clarify):
    if not clarify or time.monotonic() >= clarify.deadline:
        return
    if len(clarify.candidates) == 1 and phrase in ("对", "没错", "是的", "对的"):
        return clarify.candidates[0]
    if choice := re.fullmatch(r"(?:选)?第?([1-9一二三四五六七八九])个?", phrase):
        digit = choice[1]
        position = int(digit) if digit.isdecimal() else "零一二三四五六七八九".index(digit)
        if position <= len(clarify.candidates):
            return clarify.candidates[position - 1]
    phrase = re.sub(r"^(?:刚才)?你听错了[,，]?", "", phrase)
    words = re.fullmatch(r"(?:不是([^,，]{1,24}?)[,，]?)?(?:我说的是|我刚才说的是|应该是|正确的是|是)([一-鿿]{2,9})", phrase)
    if words and (not words[1] or words[1] == clarify.heard):
        name = words[2].removesuffix("市")
        if terms.public_city(name):
            return name


def recheck(text, pending, db):
    phrase = call_phrase(text)
    if not city_slot(phrase, pending):
        return False
    result = spoken_city(phrase, pending, active(read(db)))
    return bool(result and result[0] is None)


def typed_place(db, text):
    """Typed public names and explicit aliases only. Never autocorrect a typed place by sound."""
    phrase = call_phrase(text)
    slot = city_slot(phrase, None)
    if not slot:
        return
    name, period, _ = slot
    if terms.public_city(name):
        return name, period, False
    entries = active(read(db), spoken=False)
    target = terms.resolve(name, "place", entries).value
    if (target and any(r["domain"] == "place" and r["status"] == "active" and terms.normalize(r["heard"]) == name
                       for r in entries) and terms.public_city(target.removesuffix("市"))):
        return target.removesuffix("市"), period, True


def short_correction(text, previous):
    if not previous or time.monotonic() >= previous[0]:
        return
    raw = terms.normalize(previous[1])
    text = terms.normalize(text)
    if terms.CONTROL.search(raw):
        return
    if repair := _REPAIR.fullmatch(call_phrase(text)):
        if word := terms.subject(raw):
            return Correction(word, terms.term(repair[1]), terms.domain_for(raw + repair[1]))
        return
    changed = re.fullmatch(r"(?:刚才)?(?:你听错了[,，]?)?不是([^,，]{1,24}?)[,，]?(?:我说的是|我刚才说的是|正确读法是)([^,，]{1,24})",
                           call_phrase(text))
    if changed and changed[1] in raw:
        return Correction(changed[1], changed[2], terms.domain_for(raw + changed[2]))


def repair_evidence(request):
    if not request or request.domain != "general":
        return
    evidence = terms.shared_fragment(request.heard, request.correct)
    if evidence and not profiles._needs_review(request.heard, request.correct, request.domain):
        return evidence


def listen_again(db, text, pending, previous):
    if previous and (repair := short_correction(text, previous)):
        evidence = repair_evidence(repair)
        if evidence and read(db)["enabled"]:
            # Only a common dictionary fragment may be visible as a CLI argument.
            return {"prompt": evidence[0]}
        return None
    if recheck(text, pending, db):
        return {}


def interpret(db, text, pending=None, clarify=None, alternate=None, previous=None):
    """Resolve one read-only slot, or give a hint to the local conversational model."""
    profile = read(db)
    if request := instruction(text):
        return Reading(reply=manage(db, request, profile))
    entries = active(profile)
    phrase = terms.normalize(call_phrase(text))
    if pending and pending[0] > time.monotonic() and (confirmed := _confirmed(phrase, clarify)):
        # Selecting an option settles this request. Only a spoken correction teaches a word.
        if (profile["enabled"] and confirmed in phrase and confirmed != clarify.heard and not terms.public_city(clarify.heard)
                and not terms.CONTROL.search(clarify.heard)):
            profiles.teach(db, clarify.heard, confirmed, "place", usage="speech")
        return Reading(city=(confirmed, pending[1]))
    if short := short_correction(text, previous):
        if profile["enabled"] and (evidence := repair_evidence(short)):
            second = short_correction(alternate, previous) if alternate else None
            expected = Correction(short.heard, evidence[1], short.domain)
            if second == expected:
                short = expected
            elif second != short:
                return Reading(reply="我没听准你纠正的词，这次没记住。请再说一遍完整的两个词。")
        return Reading(reply=manage(db, short, profile))
    if _REPAIR.fullmatch(phrase):
        return Reading(reply="我还不能确定刚才哪个词听错了。请说「你听成了什么，我说的是什么」。")
    found = spoken_city(phrase, pending, entries)
    if found:
        name, period = found
        if name:
            return Reading(city=found)
        heard = city_slot(phrase, pending)[0]
        options = terms.place_candidates(heard, entries).alternatives
        if alternate:
            second = city_slot(call_phrase(alternate), pending)
            if second and second[1] == period and terms.public_city(second[0]):
                options = tuple(dict.fromkeys((second[0], *options)))
        # Never send an uncertain name to the geocoder, even on a second decoding.
        return Reading(city=found, clarify=Clarification(heard, options[:3], time.monotonic()+120))
    return Reading(hint=terms.hint(text, entries))


def clarification_prompt(clarify):
    if not clarify or not clarify.candidates:
        return "我能查天气，刚才没听清城市名。请单独说一下城市名。"
    if len(clarify.candidates) > 1:
        return "你说的是哪个城市？" + "、".join(clarify.candidates) + "？可以直接说第几个。"
    return f"你说的城市是{clarify.candidates[0]}，对吗？"
