"""Select bounded, located excerpts for mobile document questions and offline replies."""

import re

from .cognition import tokens


ACTION = re.compile(r"行动项|待办|任务清单|action items?|to[- ]?do", re.I)
ASSIGNMENT = re.compile(r"负责|责任人|分工|由谁|谁来|\b(?:owner|assigned|assignee|responsible)\b", re.I)
DEADLINE = re.compile(r"截止|期限|何时|什么时候|哪天|几号|交付时间|\b(?:when|deadline|due)\b", re.I)
ACTION_TEXT = re.compile(r"待办|负责|跟进|需[要于在]?|务必|提交|筹备|安排|交付|截止|落实|"
                         r"\b(?:must|shall|will|assigned|submit|deliver|follow up|deadline|due|to-do)\b", re.I)
DEADLINE_TEXT = re.compile(r"截止|期限|[前内]完成|前提交|周[一二三四五六日天]|"
                           r"\d+[年月日号]|\b(?:by|before|due|deadline)\b", re.I)
SUMMARY = re.compile(r"总结|摘要|概括|概述|要点|主要内容|主要讲|讲了什么|summari[sz]e|summary|overview", re.I)
KEY_POINT = re.compile(r"决定|结论|议定|目标|结果|风险|建议|\b(?:decision|conclusion|objective|result|risk)\b", re.I)
CONTINUATION = re.compile(
    r"(?:那[么]?|请|再|接着|帮我|麻烦|具体|分别|这里|其中|所以|可以)*"
    r"(?:(?:提取|整理|列出|列一下|总结|概括|总结一下|列举)(?:一下)?(?:所有|主要|其中的|里面的)?"
    r"(?:行动项|待办(?:事项)?|任务清单|要点|关键结论|风险点|负责人|截止日期)|"
    r"(?:有哪些|有什么)(?:行动项|待办(?:事项)?|风险|要点)|谁(?:来|来负责|负责|跟进)(?:[\w]{0,24})|"
    r"(?:负责人|责任人)(?:是)?谁|(?:什么时候|何时|哪天|几号)(?:截止|到期|交付|提交|完成)|"
    r"截止(?:时间|日期)?(?:是|在)?(?:什么时候|何时|哪天|几号)|"
    r"(?:第[一二三四五六七八九十\d]+[条项点]|这[一条项点])(?:呢|是什么意思|具体指什么|的依据是什么)|"
    r"\b(?:summari[sz]e(?: it)?|(?:list|extract)(?: the)? action items|who is responsible|when is it due)\b)"
    r"[呢吗？?！!。\s]*", re.I)


# A valid model envelope can still contain an unfinished answer to a document question.
MISSING_VALUE = re.compile(
    r"(?:截止(?:时间|日期)?|提交(?:时间|日期)|交付(?:时间|日期)|最后期限|负责人|责任人|行动项|结论|结果|要点)"
    r"(?:应为|分别为|是|为|如下|包括)[：:，,。.!！\s]*$"
    r"|\b(?:the deadline|the due date|the assignee|the owner|action items?) (?:is|are|include)[.:\s]*$", re.I)


def passages(result):
    source = result["text"]
    ocr = set(result.get("pdf_ocr_pages", ()))
    for segment in result["segments"]:
        kind, _, number = segment["label"].partition(":")
        value = source[segment["start"]:segment["end"]]
        for line, text in enumerate(value.splitlines(), 1):
            if kind == "page":
                location = f"第 {number} 页" + ("（OCR）" if int(number) in ocr else "")
            elif kind == "paragraph":
                location = f"第 {number} 段"
            else:
                location = f"第 {line} 行"
            for sentence in re.split(r"(?<=[。！？；])|(?<=[.!?;])\s+", text):
                sentence = sentence.strip()
                for offset in range(0, len(sentence), 360):
                    yield location, sentence[offset:offset + 360]


def document_evidence(result, question, name, previous_question, *, overview):
    # Preserve source positions when deduplicating repeated headers or boilerplate.
    unique = {}
    action_bullets = set()
    in_action_list = False
    for location, passage in passages(result):
        unique.setdefault(passage, location)
        if re.match(r"^(?:[-*•]|[0-9]+[.、)])\s*", passage):
            if in_action_list:
                action_bullets.add(passage)
        else:
            in_action_list = bool(ACTION.fullmatch(passage.strip("# ：:").strip()))
    entries = list(unique.items())
    summary = not question or overview or bool(SUMMARY.search(question))
    actions = bool(ACTION.search(question))
    if actions:
        summary = False
    terms = tokens(question.replace(name, ""))
    prior = tokens(previous_question)
    requested_location = re.search(r"第\s*(\d+)\s*([页段行])", question)
    ranked = []
    matched = set()
    asks_owner = ASSIGNMENT.search(question)
    asks_deadline = DEADLINE.search(question)
    for index, (passage, location) in enumerate(entries):
        words = tokens(passage)
        score = len(terms & words)
        if actions:
            score += 4 * bool(passage in action_bullets or ACTION_TEXT.search(passage))
        if asks_owner:
            score += 4 * bool(ASSIGNMENT.search(passage) or ACTION_TEXT.search(passage))
        if asks_deadline:
            score += 4 * bool(DEADLINE_TEXT.search(passage))
        if requested_location and location.startswith(f"第 {requested_location[1]} {requested_location[2]}"):
            score += 10
        if summary:
            score += 2 * bool(KEY_POINT.search(passage))
            score += int(index in (0, len(entries) - 1))
        previous_matches = len(prior & words)
        ranked.append((score, previous_matches, index))
        if score:
            matched.add(index)
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]))
    picked = [index for _, _, index in ranked[:8]]
    citations = {i: f"〔{entries[i][1]}〕{entries[i][0]}" for i in picked}
    # A local model can read surrounding evidence even when a paraphrase has no lexical hit.
    # Offline replies present only supported passages, never an inferred answer.
    selected = [i for i in picked if summary or i in matched][:4]
    if summary:
        selected.sort()
    heading = "要点摘录" if summary else "与行动项有关的原文" if actions else "与问题有关的原文"
    offline = heading + "\n" + "\n".join(citations[i] for i in selected) if selected else "从可读取的原文中未找到与这个问题直接对应的内容。"
    evidence = {"format": "document", "overview": offline, "excerpt": "\n".join(citations[i] for i in picked),
                "truncated": len(entries) > len(picked)}
    if len(entries) == 1 and result["segments"][0]["label"] == "text":
        evidence.update(excerpt=entries[0][0], location=entries[0][1])
    evidence["locations"] = list(dict.fromkeys(entries[i][1] for i in picked))
    return evidence
