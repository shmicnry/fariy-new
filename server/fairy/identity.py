"""Explicit speaker/subject frames for a small, verifiable personal-memory question class."""

import re


_REQUEST = re.compile(r"^(?:请(?:帮我)?记住|帮我记住|记住|请记下|记下)[：:,，\s]*")
# A possessive, reported speech or plural subject cannot establish a personal fact.
_DIRECT = re.compile(
    r"^(?:我|本人|用户)(?:现在|平时|经常|最近|一般|通常|一直|比较|特别|最|很|更|不|也|只|想|爱|会)*"
    r"(?:喜欢|偏好|偏爱|不爱|爱好是|习惯|需要|讨厌|希望|擅长|住在|叫|是|在|正在|选择|想要|喝|吃|用|看|听|学习)"
)


def infer_subject(quote, source=None):
    text = _REQUEST.sub("", quote.strip())
    if source is not None and not _REQUEST.sub("", source.strip()).startswith(text):
        return "unspecified"
    return "owner" if _DIRECT.match(text) else "unspecified"


def normalized_fact(quote, subject):
    text = _REQUEST.sub("", quote.strip())
    labels = {
        "owner": "用户",
        "assistant": "助手",
        "other": "其他人物",
        "unspecified": "主体待明确",
    }
    if subject == "owner" and re.match(r"^(?:我|本人|用户)", text):
        return re.sub(r"^(?:本人|用户|我)", "用户", text)
    return (
        labels.get(subject, "主体待明确") + "的已确认陈述（原文引用）：“" + quote + "”"
    )


def personal_question(text):
    # Only this explicit question shape is grounded by this rule. Other intents stay with the model.
    match = re.fullmatch(
        r"(?:请问[，,\s]*)?(我|你)(?:现在|平时|日常|一般|最)?喜欢喝(?:什么|啥|哪种饮料|哪种饮品|哪种茶)[？?。\s]*(.*)",
        text.strip(),
    )
    if not match:
        return None
    suffix = match.group(2).strip()
    if suffix and not re.match(
        r"^(?:只根据|只用|如果没有|没有记录|请直接|别猜|不要猜|请根据|请只)", suffix
    ):
        return None
    return "owner" if match.group(1) == "我" else "assistant"


def ground_personal_answer(context):
    subject = context.get("query_subject")
    if context.get("intent") != "personal_drink_preference":
        return None
    if subject == "assistant":
        preferences = []
        memory_ids = []
        for entry in context["entries"]:
            if (entry.get("kind") != "quoted_memory" or entry.get("subject") != "assistant"
                    or entry.get("review_status") != "confirmed"):
                continue
            drink = re.fullmatch(
                r"(?:Fairy|助手|你|我)(?:最|平时|现在)?(?:喜欢|爱|偏好)(?:喝|饮用)"
                r"([\w\u4e00-\u9fff、 ]{1,36})[。.!！]?", entry.get("quote", "").strip(), re.I,
            )
            if drink:
                preferences.append(drink[1].strip())
                memory_ids.append(entry["id"])
        if preferences:
            return {
                "reply": "我偏爱" + "、".join(dict.fromkeys(preferences)) + "。",
                "basis": "confirmed_memory",
                "memory_ids": memory_ids,
            }
        return {
            "reply": "说不上来，我还没有特别偏爱的饮品。",
            "basis": "assistant_identity",
            "memory_ids": [],
        }
    facts = [
        e
        for e in context["entries"]
        if e.get("kind") == "quoted_memory"
        and e.get("subject") == "owner"
        and re.search(r"(?:喜欢|偏好|爱|只)(?:喝|饮用)", e.get("quote", ""))
    ]
    if not facts:
        return {
            "reply": "目前没有可用的、已确认的你的饮品偏好记录，所以我不知道你喜欢喝什么。",
            "basis": "no_confirmed_memory",
            "memory_ids": [],
        }
    statements = [
        e["statement"].replace("用户", "你", 1).rstrip("。.!！") for e in facts
    ]
    reply = (
        "根据你已确认的记忆，" + statements[0] + "。"
        if len(statements) == 1
        else "你已确认的相关记忆有：\n" + "\n".join("- " + t for t in statements)
    )
    return {
        "reply": reply,
        "basis": "confirmed_memory",
        "memory_ids": [e["id"] for e in facts],
    }
