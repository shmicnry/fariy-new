"""Induce small, inspectable data transformations. No generated code or tool calls."""

from __future__ import annotations

import re
from collections import Counter
from fractions import Fraction

from . import home_patterns
from .home_library import terms

FIELD = re.compile(r"([\w -]{2,32})[：:]\s*(.{1,200})")
QUANTITY = r"([0-9]{1,9})\s*([A-Za-z\u3400-\u9fff]{1,12})"
PAIR = re.compile(QUANTITY + r"\s*(?:=>|→)\s*" + QUANTITY)
VALUE = re.compile(QUANTITY)


def _fields(lines):
    return [(m[1].strip(), m[2].strip()) for line in lines if (m := FIELD.fullmatch(line.strip()))]


def _pairs(lines):
    return [(int(m[1]), m[2], int(m[3]), m[4]) for line in lines if (m := PAIR.fullmatch(line.strip()))]


def _sentences(content):
    return [item.strip() for item in re.split(r"(?<=[。！？!?])|\n", content) if item.strip()]


def propose(content, goal):
    """Reserve independent examples for verification. Never use them to fit the rule."""
    lines = content.splitlines()
    marked = any(home_patterns.MARKED.match(line) for line in lines)
    if "->" in content and (marked or any(home_patterns.BROKEN_PAIR.fullmatch(line) for line in lines)):
        return None
    if "=>" in content or "→" in content:
        rows = home_patterns.rows(content)
        if marked:
            return home_patterns.fit_template(rows)
        affine = home_patterns.fit_affine(rows)
        if affine:
            return affine
    pairs = _pairs(lines)
    if pairs:
        a, unit, b, target = pairs[0]
        if not a or not b or not home_patterns.compatible_units(unit, target):
            return None
        return {
            "method": "按样例换算",
            "unit": unit,
            "target": target,
            "numerator": b,
            "denominator": a,
        }
    fields = _fields(lines)
    if len(fields) >= 4:
        labels = list(dict.fromkeys(label for label, _ in fields[: len(fields) // 2]))[:12]
        if len(labels) >= 2:
            return {"method": "按字段提取", "labels": labels}
    if marked or any(home_patterns.UNMARKED.match(line) for line in lines):
        return None
    # A recurring subject can become a reusable filter, even in plain prose.
    sentences = _sentences(content)
    if len(sentences) > 1:
        trained = set(terms(sentences[0]))
        interest = set(terms(goal))
        anchors = sorted(trained, key=lambda k: (k not in interest, -len(k), k))
        return {"method": "筛选相关原句", "anchors": [k for k in anchors if len(k) > 1][:16]}
    return None


def apply(method, content):
    """Fail closed on unfamiliar inputs. Results are plain text only."""
    kind = method["method"]
    if kind in home_patterns.METHODS:
        return home_patterns.apply(method, content)
    if kind == "按样例换算":
        if not home_patterns.compatible_units(method["unit"], method["target"]):
            return ""
        value = VALUE.fullmatch(content.strip())
        if not value or value[2] != method["unit"]:
            return ""
        result = Fraction(int(value[1]) * method["numerator"], method["denominator"])
        return f"{result} {method['target']}"
    if kind == "按字段提取":
        fields = _fields(content.splitlines())
        return "\n".join(f"{key} · {val}" for key, val in fields if key in method["labels"])[:4000]
    if kind == "筛选相关原句":
        return "\n".join(
            line for line in _sentences(content) if set(terms(line)).intersection(method["anchors"])
        )[:4000]
    return ""


def practice(method, content):
    """Return a tested method and check count, or an explicit abstention."""
    if not method:
        return None, 0
    if method["method"] in home_patterns.METHODS:
        return home_patterns.practice(method, home_patterns.rows(content))
    lines = content.splitlines()
    if method["method"] == "按样例换算":
        examples = _pairs(lines)
        distinct = {x for x, *_ in examples}
        if len(distinct) < 3 or len(examples) != sum(bool(line.strip()) for line in lines):
            return None, 0
        for index, (x, unit, y, target) in enumerate(examples):
            if apply(method, f"{x} {unit}") != f"{y} {target}":
                return None, index + 1
        return method, len(distinct) - 1
    if method["method"] == "按字段提取":
        fields = _fields(lines)
        split = len(fields) // 2
        unseen = [pair for pair in fields[split:] if pair not in fields[:split]]
        if {key for key, _ in unseen} != set(method["labels"]):
            return None, 0
        sample = "\n".join(f"{key}：{value}" for key, value in unseen)
        expected = "\n".join(f"{key} · {value}" for key, value in unseen)
        if apply(method, sample) == expected and not apply(method, "无关列名：忽略"):
            return method, len(unseen) + 1
        return None, 1
    sentences = _sentences(content)
    if len(sentences) < 3:
        return None, 0
    # Tune on the middle passages. Only the final passage tests the tuned filter.
    counts = Counter(k for line in sentences[1:-1] for k in set(terms(line)))
    anchors = [k for k in method["anchors"] if counts[k]]
    if not anchors:
        return None, 0
    candidate = {**method, "anchors": anchors[:4]}
    if apply(candidate, sentences[-1]) == sentences[-1] and not apply(candidate, "无关样本 0000"):
        return candidate, 2
    return None, 1


def digest(content, goal):
    """Select original sentences relevant to the goal and recurring terms."""
    sentences = _sentences(content)
    if not sentences:
        return ""
    keys = set(terms(goal))
    frequencies = Counter(k for line in sentences for k in set(terms(line)))

    def score(line):
        words = set(terms(line))
        return (len(words & keys), sum(frequencies[k] > 1 for k in words) / max(1, len(words)))

    return max(sentences, key=score)[:240]
