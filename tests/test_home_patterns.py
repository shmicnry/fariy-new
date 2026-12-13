"""Only tests named pure run without a disposable PostgreSQL instance."""

import json

import pytest

from fairy import home_methods
from fairy.home_learning import _example

from tests.test_home import setup
from tests.test_home_growth import EXAMPLES, advance, growth, request
from tests.test_home_spaces import ROOT, put

TEMPERATURE = "0 C => 32 F\n5 C => 41 F\n10 C => 50 F\n15 C => 59 F"
REVERSE = "32 华氏度 → 0 摄氏度\n41 华氏度 → 5 摄氏度\n50 华氏度 → 10 摄氏度\n-40 华氏度 → -40 摄氏度"
CODES = "\n".join(
    f"文本示例：{code} => 单号【{code}】" for code in ("A12", "B34", "C56", "D78")
)
CASES = [
    (TEMPERATURE, "带偏移换算", "1 C", "169/5 F", "1 K"),
    (CODES, "按模板转换", "E90", "单号【E90】", "E9a"),
]


def learn(sample):
    proposal = home_methods.propose(sample, "")
    # Practice and review see the persisted JSON form.
    return home_methods.practice(json.loads(json.dumps(proposal)), sample)


@pytest.mark.parametrize("sample,kind,value,expected,unknown", CASES)
def test_pure_fit_and_review(sample, kind, value, expected, unknown):
    rule, checks = learn(sample)
    assert rule and rule["method"] == kind and checks >= 2
    assert home_methods.apply(rule, value) == expected
    assert not home_methods.apply(rule, unknown)
    assert learn(sample) == (rule, checks)
    example = _example(rule).split("示例输入 · ")[-1]
    assert home_methods.apply(rule, example)
    lines = sample.splitlines()
    # The two reserved rows must have no influence on the proposed parameters.
    assert home_methods.propose("\n".join(lines[:2]), "") == rule
    for i in range(4):
        bad = lines.copy()
        bad[i] = bad[i].replace(" F", " K").replace("单号", "编号")
        if i >= 2:
            assert home_methods.propose("\n".join(bad), "") == rule
        assert learn("\n".join(bad))[0] is None
        duplicate = lines.copy()
        duplicate[i] = lines[(i + 1) % 4]
        assert learn("\n".join(duplicate))[0] is None
    for bad in (lines[:3], lines + [lines[1]], lines + ["其他内容"]):
        assert learn("\n".join(bad))[0] is None


def test_pure_fractional_parameters_are_learned():
    reverse, _ = learn(REVERSE)
    assert reverse and home_methods.apply(reverse, "33 华氏度") == "5/9 摄氏度"
    assert "5/9" in _example(reverse) and "160/9" in _example(reverse)
    # Same labels, a different synthetic scale. Neither coefficient is a lookup.
    synthetic = "1 C => 2 F\n3 C => 5 F\n5 C => 8 F\n7 C => 11 F"
    rule, _ = learn(synthetic)
    assert rule and home_methods.apply(rule, "0 C") == "1/2 F"
    assert home_methods.apply(rule, "-2 C") == "-5/2 F"
    degrees, _ = learn(TEMPERATURE.replace(" C", "℃").replace(" F", "℉"))
    assert degrees and home_methods.apply(degrees, "-40℃") == "-40 ℉"
    assert not home_methods.apply(rule, "999999999 C")  # output bound
    for invalid in (
        "1000000000 C",
        "1.2 C",
        "1 C\n2 C",
        "1 c",
        "1 C!",
        "9" * 8000 + " C",
    ):
        assert not home_methods.apply(rule, invalid)


@pytest.mark.parametrize(
    "bad",
    [
        TEMPERATURE.replace("59", "58"),
        TEMPERATURE.replace("41", "42"),
        TEMPERATURE + "\n20 C => 69 F",
        TEMPERATURE.replace("15 C => 59 F", "010 C => 50 F"),
        TEMPERATURE.replace("10 C", "10 K"),
        TEMPERATURE.replace("10 C", "10 ℃"),
        TEMPERATURE.replace(" F", " kg"),
        TEMPERATURE.replace(" F", " C"),
        TEMPERATURE.replace("15 C", "1000000000 C"),
        TEMPERATURE.replace("59 F", "1000000000 F"),
        "-1 ℃ => 2 kg\n-2 ℃ => 3 kg\n-3 ℃ => 4 kg\n-4 ℃ => 5 kg",
        "1 C => 5 F\n2 C => 5 F\n3 C => 5 F\n4 C => 5 F",
        "999999990 C => 1 F\n999999991 C => 3 F\n999999992 C => 5 F\n999999993 C => 7 F",
    ],
)
def test_pure_reject_numeric(bad):
    assert learn(bad)[0] is None


@pytest.mark.parametrize(
    "unit,target", [("C", "kg"), ("摄氏度", "C"), ("米", "K"), ("F", "F")]
)
def test_pure_reject_temperature_fallback(unit, target):
    sample = "\n".join(f"{i} {unit} => {i * 2} {target}" for i in range(1, 5))
    assert learn(sample)[0] is None
    old = dict(
        method="按样例换算", unit=unit, target=target, numerator=2, denominator=1
    )
    assert home_methods.apply(old, f"10 {unit}") == ""


@pytest.mark.parametrize(
    "sample",
    [
        TEMPERATURE.replace(" C", " 摄氏度")
        .replace(" F", " 华氏度")
        .replace("=>", "->"),
        "文本示例：A1 -> 甲A1\n日期：周一\n文本示例：A2 -> 甲A2\n日期：周二",
    ],
)
def test_pure_reject_malformed_examples_before_other_rules(sample):
    assert learn(sample)[0] is None


def test_pure_template_affixes_and_negative_inputs():
    for prefix, suffix in [("批次-", ""), ("", "_完"), ("【", "】")]:
        sample = CODES.replace("单号【", prefix).replace("】", suffix)
        rule, checks = learn(sample)
        assert rule and checks >= 3
        assert home_methods.apply(rule, "Z01") == prefix + "Z01" + suffix
        for invalid in (
            "",
            "z01",
            "Z1",
            "Z011",
            "ZZ1",
            "001",
            "Z０1",
            "Z01\n",
            "Z01;",
            "Z" * 8000,
        ):
            assert not home_methods.apply(rule, invalid)


def test_pure_ambiguity_on_new_code_and_max_lengths():
    rule, _ = learn(CODES.replace("单号【", "Z01【"))
    assert rule and not home_methods.apply(rule, "Z01")
    codes = [c * 32 for c in "abcd"]
    sample = "\r\n".join(f"文本示例:{v} → {'左' * 16}{v}{'右' * 16}" for v in codes)
    rule, _ = learn(sample)
    assert (
        rule and home_methods.apply(rule, "e" * 32) == "左" * 16 + "e" * 32 + "右" * 16
    )
    assert not home_methods.apply(rule, "e" * 33)


@pytest.mark.parametrize(
    "bad",
    [
        CODES.replace("单号【", "").replace("】", ""),
        CODES.replace("单号【A12】", "A12A12"),
        CODES.replace("单号【D78】", "单号【D79】"),
        CODES.replace("C56", "c56"),
        CODES.replace("单号", "甲" * 17),
        CODES.replace("单号", "<b>"),
        CODES.replace("单号", "${x}"),
        CODES.replace("A12", "A" * 33),
        CODES.replace("文本示例：", "", 1),
        CODES.replace("文本示例：", ""),
        CODES.replace("文本示例：", "文本示例 ："),
        CODES.replace("=>", "->"),
        CODES.replace("\n", "\x0b"),
        CODES.replace("单号", "甲" * 16),
        CODES.replace("A12", "Ａ12"),
        CODES + "\n文本示例：E90 => 单号【E90】\n车次：T6",
        "\n".join(f"文本示例：{v} => {v}A" for v in ("AA", "BC", "DE", "FG")),
    ],
)
def test_pure_reject_template_without_fallback(bad):
    assert learn(bad)[0] is None


def test_pure_legacy_methods():
    for sample in (EXAMPLES, EXAMPLES + "\n6 箱 => 72 支"):
        rule, checks = learn(sample)
        assert rule["method"] == "按样例换算" and checks == len(sample.splitlines()) - 1
        assert home_methods.apply(rule, "7 箱") == "84 支"
    assert learn(EXAMPLES.replace("60", "59"))[0] is None
    ratio, _ = learn("1 C => 2 F\n2 C => 4 F\n3 C => 6 F\n4 C => 8 F")
    assert ratio["method"] == "按样例换算"
    fields, _ = learn("车次：T6\n站台：北侧\n车次：G1\n站台：南侧")
    assert home_methods.apply(fields, "车次：D3") == "车次 · D3"
    fields, _ = learn("文本示例：甲\n出处：春\n文本示例：乙\n出处：冬")
    assert fields and fields["method"] == "按字段提取"
    prose, _ = learn("白鹭喜欢浅水。白鹭迁徙。白鹭清晨觅食。")
    assert home_methods.apply(prose, "白鹭降落。") == "白鹭降落。"
    numbered, _ = learn("1 白鹭栖息 → 河岸\n2 白鹭迁徙 → 湖区\n3 白鹭觅食 → 浅滩")
    assert numbered and numbered["method"] == "筛选相关原句"


@pytest.mark.parametrize("sample,kind,value,expected,unknown", CASES)
def test_pattern_lifecycle(owner_app, sample, kind, value, expected, unknown):
    from datetime import UTC, datetime, timedelta

    from fairy.home_learning import review_due

    app, c = owner_app
    setup(c, auto_learn=True, autonomous=True, activities=["read"], daily_limit=1)
    title = "转换练习"
    kid = put(c, "life", sample, title)["id"]
    request(c, kid, "life").raise_for_status()
    assert advance(app)["checkpoint"] == 1
    assert not growth(c, "life")["skills"]
    assert advance(app)["status"] == "completed"
    data = growth(c, "life")
    (skill,) = data["skills"]
    assert data["lessons"][0]["verified"] and skill["method"] == kind
    assert "示例输入" in skill["example"] and skill["source_ids"] == [kid]
    path = ROOT + "/growth/life/skills/" + skill["id"]
    assert c.post(path + "/run", json={"text": unknown}).status_code == 422
    assert (
        c.post(
            path.replace("/life/", "/work/") + "/run", json={"text": value}
        ).status_code
        == 404
    )
    assert c.post(path + "/run", json={"text": value}).json()["output"] == expected

    def ask(key):
        return (
            c.post(
                "/v2/turns",
                json={"text": f"使用学到的技能 {title} {value}"},
                headers={"Idempotency-Key": key},
            )
            .raise_for_status()
            .json()["reply"]
        )

    assert expected in ask("learned")
    assert growth(c, "life")["skills"][0]["uses"] == 2
    due = (datetime.now(UTC) + timedelta(days=2)).replace(hour=4, minute=0)
    assert review_due(app.state.home, due)["reviewed"]
    assert growth(c, "life")["lessons"][0]["reviews"] == 1
    c.delete(ROOT + "/knowledge/" + kid).raise_for_status()
    assert growth(c, "life") == {"skills": [], "lessons": []}
    assert c.post(path + "/run", json={"text": value}).status_code == 404
    assert expected not in ask("withdrawn")


@pytest.mark.parametrize("sample,value", [(TEMPERATURE, "1 C"), (CODES, "E90")])
def test_pattern_rejection(owner_app, sample, value):
    app, c = owner_app
    setup(c)
    kid = put(c, "work", sample)["id"]
    request(c, kid).raise_for_status()
    advance(app)
    advance(app)
    (skill,) = growth(c)["skills"]
    path = ROOT + "/growth/work/skills/" + skill["id"]
    c.put(
        ROOT + "/spaces/work",
        json={
            "revision": 0,
            "goal": "暂停技能",
            "tools": ["import", "learn", "search"],
        },
    ).raise_for_status()
    assert c.post(path + "/run", json={"text": value}).status_code == 403
    c.post(path + "/reject").raise_for_status()
    assert not growth(c)["skills"] and not growth(c)["lessons"][0]["verified"]
    assert c.post(path + "/reject").status_code == 404


@pytest.mark.parametrize(
    "sample",
    [
        TEMPERATURE.replace("59", "58"),
        CODES.replace("单号【D78】", "编号【D78】"),
        CODES + "\n" * 32000 + "文本示例：Z10 => 编号【Z10】",
    ],
)
def test_pattern_contradiction_keeps_only_excerpt(owner_app, sample):
    app, c = owner_app
    setup(c)
    kid = put(c, "work", sample)["id"]
    request(c, kid).raise_for_status()
    advance(app)
    assert advance(app)["status"] == "completed"
    data = growth(c)
    assert not data["skills"] and not data["lessons"][0]["verified"]
