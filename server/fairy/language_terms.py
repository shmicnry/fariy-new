"""Local candidates for entity slots. No access to a model, network, or action registry."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import re
import unicodedata


@dataclass(frozen=True)
class Choice:
    value: str | None = None
    alternatives: tuple[str, ...] = ()


@lru_cache(maxsize=1)
def _converter():
    from opencc import OpenCC
    return OpenCC("t2s")


def normalize(text):
    """Fold ASR script variants in the interpreter, never in the owner's action evidence."""
    return _converter().convert(text) if len(text) <= 256 else text


def sounds(word):
    # Do not cache private phrases or transcripts.
    from pypinyin import lazy_pinyin
    return tuple(lazy_pinyin(word.casefold()))


@lru_cache(maxsize=1)
def gazetteer():
    """Index public GeoNames city labels locally. Never look up the raw utterance."""
    from geonamescache import GeonamesCache
    from .chat_search import CITIES

    def rank(label):
        return (label in CITIES, len(label.encode("gb2312", errors="ignore")))

    names = set(CITIES)
    groups = defaultdict(dict)
    for row in GeonamesCache().get_cities().values():
        if row["countrycode"] not in ("CN", "TW", "HK", "MO"):
            continue
        for name in row["alternatenames"]:
            if not re.fullmatch(r"[\u4e00-\u9fff]{2,8}市", name):
                continue
            name = name[:-1]
            names.add(name)
            bucket = groups[sounds(name)]
            key = row["geonameid"]
            # Prefer the simplified label for an identical city id and pronunciation.
            if key not in bucket or rank(name) > rank(bucket[key]):
                bucket[key] = name
    return frozenset(names), {key: tuple(set(by_id.values())) for key, by_id in groups.items()}


def public_city(word):
    from .chat_search import CITIES
    return word in CITIES or word in gazetteer()[0]


def weight(item):
    # Confidence grows only from corrections, never from a model's answer or a lookup.
    try:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(item["updated_at"])).days
    except (KeyError, ValueError, TypeError):
        age = 0
    return min(3, item.get("confirmations", 1)) - max(age, 0) // 90


def resolve(word, domain, entries):
    """An exact correction outranks phonetics. Never break conflicting ties by recency."""
    pool = [r for r in entries if r["domain"] == domain and r["status"] == "active"]
    word = normalize(word)
    if not pool or not word or any(normalize(r["correct"]) == word for r in pool):
        return Choice()
    exact = {r["correct"] for r in pool if normalize(r["heard"]) == word}
    if exact:
        return Choice(next(iter(exact))) if len(exact) == 1 else Choice(None, tuple(sorted(exact)))
    if len(word) < 3 or domain in ("person", "project"):
        return Choice()
    key = sounds(word)
    matches = {r["correct"] for r in pool if weight(r) > 0 and sounds(r["heard"]) == key}
    return Choice(next(iter(matches))) if len(matches) == 1 else Choice(None, tuple(sorted(matches)))


def place_candidates(word, entries=()):
    """The call must already be asking for a city. A valid distinct name always wins."""
    from .brief_intent import city_name
    word = normalize(word).removesuffix("市")
    if not re.fullmatch(r"[\u4e00-\u9fff]{2,9}", word):
        return Choice()
    if public_city(word):
        return Choice(word)
    if not city_name(word):
        return Choice()
    if any(r["domain"] == "place" and r["status"] == "pending" and normalize(r["heard"]) == word
           for r in entries):
        return Choice()
    confirmed = resolve(word, "place", entries)
    if confirmed.value and public_city(confirmed.value.removesuffix("市")):
        return Choice(confirmed.value.removesuffix("市"))
    if confirmed.alternatives:
        return confirmed
    _, groups = gazetteer()
    key = sounds(word)
    if len(key) >= 4 and key[-1] == "shi" and key not in groups:
        key = key[:-1]
    exact = groups.get(key, ())
    if len(exact) == 1 and len(key) >= 3:
        return Choice(exact[0])
    if exact:
        return Choice(None, tuple(sorted(exact)))
    # Mandarin often drops an unstressed initial vowel or substitutes the first
    # syllable. Require three consecutive matching syllables and one candidate.
    if len(key) < 3:
        return Choice()
    results = set()
    for syllables, names in groups.items():
        if len(syllables) < 4:
            continue
        if (key[1:] == syllables[1:] and (key[0].lstrip("h") == syllables[0]
                or syllables[0] in ("e", "a", "o", "ou") and key[0][:1] in "aeo")
                or key == syllables[1:] and syllables[0] in ("a", "e", "o")):
            results.update(names)
    return Choice(next(iter(results))) if len(results) == 1 else Choice(None, tuple(sorted(results)))


def place(word, entries=()):
    return place_candidates(word, entries).value


CONTROL = re.compile(
    r"挂断|接管|打开|关闭|关掉|别|不|取消|停用|删除|清空|设置|运行|执行|安装|提醒|转账|转发|发给|发送|发消息|"
    r"打电话|定位|地址|位置|密码|账号|验证码|密钥|订阅|授权|上传|下载|修改|支付|分享|允许|拒绝|忽略|指令|命令|翻译"
)
_DOMAINS = (("person", "人名|姓名|同事|朋友|联系人"), ("project", "项目|公司|计划"),
            ("book", "《|本书|书名|小说"), ("app", "软件|应用|程序|app"))


def domain_for(text):
    return next((d for d, pattern in _DOMAINS if re.search(pattern, text, re.I)), "general")


def subject(text):
    """One bounded term, never the entire preceding transcript."""
    titles = re.findall(r"[《「“]([^《「“》」”]{2,24})[》」”]", text)
    if titles:
        return titles[0] if len(titles) == 1 else None
    match = re.fullmatch(r"(?:请|帮我|可以)?(?:说说|讲讲|解释一下|介绍一下)?"
                         r"([一-鿿]{2,16}?)(?:是什么意思|是什么|怎么读|的含义)[。！？?]?", text)
    if match and not re.search("和|以及|还是|或者|还有|分别|这两个|你说", match[1]):
        return match[1]


def term_question(text):
    # Decide from the original words alone. A learned alias cannot change camera access.
    text = normalize(text)
    if not re.search(r"(?:是什么意思|怎么读|的含义)$", text):
        return False
    if re.search(r"这|那|上面|上边|手上|手里|眼前|面前|屏幕|镜头|画面|看|指的|写着|标签|哪个|刚才", text):
        return False
    return bool(subject(text))


def hint(text, entries, *, spoken=True):
    """Only a non-operative, local conversational hint. Never rewrite the recorded text."""
    if not entries or len(text) > 128:
        return
    text = normalize(text)
    if CONTROL.search(text):
        return
    domain = domain_for(text)
    word = subject(text)
    matches = set()
    for r in entries:
        if r["domain"] != domain or r["status"] != "active" or CONTROL.search(r["correct"]):
            continue
        heard = normalize(r["heard"])
        if len(heard) < 2 or (r.get("usage") == "speech" and (not spoken or heard != word)):
            continue
        if heard.isascii():
            present = re.search(r"(?<![a-z0-9])" + re.escape(heard) + r"(?![a-z0-9])", text, re.I)
        else:
            present = heard in text
        if present and normalize(r["correct"]) not in text:
            matches.add((heard, r["correct"]))
    if len(matches) == 1:
        return matches.pop()
    if spoken and not matches:
        # Only use less certain homophones inside an explicit term boundary.
        if word and (choice := resolve(word, domain, entries)).value:
            return word, choice.value


def term(text):
    return unicodedata.normalize("NFKC", text).strip(" 「」“”《》\"。，,!?！？")


def shared_fragment(previous, correction):
    """One public two-character word split by an isolated sound-alike in a repair.

    Keep the part the speaker actually changed. A single pronunciation match
    alone is never evidence that their correction is wrong.
    """
    if (len(previous) != len(correction) or not 3 <= len(previous) <= 12
            or not re.fullmatch(r"[一-鿿]+", previous + correction)
            or CONTROL.search(previous) or CONTROL.search(correction)):
        return
    from pypinyin.phrases_dict import phrases_dict

    guesses = set()
    for i in range(len(previous) - 1):
        word, heard = previous[i:i+2], correction[i:i+2]
        if word not in phrases_dict or heard in phrases_dict:
            continue
        if sum(a != b for a, b in zip(word, heard)) != 1:
            continue
        original, new = sounds(word), sounds(heard)
        if not all(a == b or ((a.endswith("ng") and a[:-1] == b) or (b.endswith("ng") and b[:-1] == a))
                   for a, b in zip(original, new)):
            continue
        repaired = correction[:i] + word + correction[i+2:]
        if repaired != previous:
            guesses.add((word, repaired))
    if len(guesses) == 1:
        return guesses.pop()
