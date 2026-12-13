"""Two bounded, data-only rules. Fit the first two rows, reserve all later rows."""

from __future__ import annotations

import re
from fractions import Fraction

AFFINE = "带偏移换算"
TEMPLATE = "按模板转换"
METHODS = (AFFINE, TEMPLATE)
LIMIT = 999_999_999
# Only recognize scales of the same dimension. No conversion factors are built in.
SCALES = {
    "C": "C",
    "°C": "C",
    "℃": "C",
    "摄氏度": "C",
    "F": "F",
    "°F": "F",
    "℉": "F",
    "华氏度": "F",
    "K": "K",
    "开尔文": "K",
}
QUANTITY = r"(-?[0-9]{1,9}) *(°?[A-Za-z℃℉\u3400-\u9fff]{1,12})"
VALUE = re.compile(QUANTITY)
PAIR = re.compile(QUANTITY + r" *(?:=>|→) *" + QUANTITY)
CODE = re.compile(r"[A-Za-z0-9]{1,32}")
TEXT_PAIR = re.compile(
    r"文本示例[：:] *("
    + CODE.pattern
    + r") *(?:=>|→) *([A-Za-z0-9\u3400-\u9fff【】_-]{1,64})"
)
# Reserve example syntax even when parsing fails. Numbered prose may also use arrows.
MARKED = re.compile(r"\s*文本示例\s*[：:]")
UNMARKED = re.compile(
    r"\s*(?:[A-Za-z0-9]+\s*(?:=>|→)|[+-]?[0-9].*(?:=>|→)\s*[+-]?[0-9])"
)
BROKEN_PAIR = re.compile(r"\s*" + QUANTITY + r"\s*->\s*" + QUANTITY + r"\s*")


def compatible_units(unit, target):
    left, right = SCALES.get(unit), SCALES.get(target)
    if not left and not right:
        return True
    return left is not None and right is not None and left != right


def rows(content):
    # splitlines() would silently accept control characters as row separators.
    lines = content.replace("\r\n", "\n").split("\n")
    return [row for line in lines if (row := line.strip(" "))]


def _quantity_pair(line):
    match = PAIR.fullmatch(line)
    if not match or match[2] not in SCALES or match[4] not in SCALES:
        return None
    return int(match[1]), match[2], int(match[3]), match[4]


def fit_affine(rows):
    if len(rows) < 2:
        return None
    first, second = map(_quantity_pair, rows[:2])
    if not first or not second:
        return None
    x, unit, y, target = first
    x2, unit2, y2, target2 = second
    if (unit, target) != (unit2, target2) or SCALES[unit] == SCALES[target] or x == x2:
        return None
    slope = Fraction(y2 - y, x2 - x)
    offset = y - slope * x
    if slope <= 0 or not offset or max(slope, abs(offset)) > LIMIT:
        return None
    return {
        "method": AFFINE,
        "unit": unit,
        "target": target,
        "slope": str(slope),
        "offset": str(offset),
        "sample": f"{x} {unit}",
    }


def _shape(code):
    return "".join("9" if c.isdigit() else "A" if c.isupper() else "a" for c in code)


def _template_pair(line):
    match = TEXT_PAIR.fullmatch(line)
    if not match:
        return None
    code, output = match.groups()
    pos = output.find(code)
    # rfind also catches overlapping copies, e.g. AA in AAA.
    if pos < 0 or pos != output.rfind(code):
        return None
    prefix, suffix = output[:pos], output[pos + len(code) :]
    if not 1 <= max(len(prefix), len(suffix)) <= 16:
        return None
    return code, prefix, suffix


def fit_template(rows):
    if len(rows) < 2:
        return None
    first, second = map(_template_pair, rows[:2])
    if not first or not second:
        return None
    code, prefix, suffix = first
    other = second[0]
    if code == other or _shape(code) != _shape(other) or first[1:] != second[1:]:
        return None
    return {
        "method": TEMPLATE,
        "prefix": prefix,
        "suffix": suffix,
        "shape": _shape(code),
        "sample": code,
    }


def apply(rule, value):
    if rule["method"] == AFFINE:
        match = VALUE.fullmatch(value.strip(" "))
        if not match or match[2] != rule["unit"]:
            return ""
        result = Fraction(rule["slope"]) * int(match[1]) + Fraction(rule["offset"])
        return f"{result} {rule['target']}" if abs(result) <= LIMIT else ""
    if not CODE.fullmatch(value) or _shape(value) != rule["shape"]:
        return ""
    output = rule["prefix"] + value + rule["suffix"]
    return output if output.find(value) == output.rfind(value) else ""


def practice(rule, rows):
    if len(rows) < 4:
        return None, 0
    seen = set()
    affine = rule["method"] == AFFINE
    for index, line in enumerate(rows):
        if affine:
            pair = _quantity_pair(line)
            if not pair:
                return None, 0
            x, unit, y, target = pair
            value, expected = f"{x} {unit}", f"{y} {target}"
        else:
            match = TEXT_PAIR.fullmatch(line)
            if not match:
                return None, 0
            value, expected = match.groups()
        if value in seen or apply(rule, value) != expected:
            return None, max(0, index - 1)
        seen.add(value)
    checks = len(rows) - 2
    if not affine:
        # Probe a wrong width and a forbidden character through the runtime matcher.
        for invalid in (rule["sample"][:-1], rule["sample"][:-1] + "/"):
            checks += 1
            if apply(rule, invalid):
                return None, checks
    return rule, checks


def example(rule):
    if rule["method"] == AFFINE:
        offset = Fraction(rule["offset"])
        sign = "+" if offset > 0 else "−"
        description = (
            f"{rule['unit']} × {rule['slope']} {sign} {abs(offset)} → {rule['target']}"
        )
    else:
        description = rule["prefix"] + "〈输入〉" + rule["suffix"]
    return description + " · 示例输入 · " + rule["sample"]
