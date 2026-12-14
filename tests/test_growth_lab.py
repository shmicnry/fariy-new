"""Constrained code generation, isolated evaluation and fail-closed adoption."""
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from fairy import growth_lab as lab


ALIAS = "到点叫我一下"
REQUEST = "明天下午三点开会，" + ALIAS


@pytest.mark.parametrize(("phrase", "alias"), [
    ("明天下午三点开会，", ALIAS),
    ("明天上午九点交报告，", "到时通知我"),
    ("明天下午三点开会，", "到点提醒一下我"),
    ("我明天08:30喝水。", "到时候喊我一声"),
    ("后天上午九点半我要参加培训；", "记得到点通知我"),
    ("明早九点取快递, ", "请到点通知我一下"),
])
def test_only_the_exact_suffix_changes(phrase, alias):
    original = phrase + alias + "。"
    assert lab.allowed(alias) and lab.detect(original) == alias
    result = lab.normalize(original, alias)
    assert result == phrase + "记得提醒我。"
    assert lab.normalize(result, alias) == result
    assert lab.normalize(original, "麻烦你到时叫我一声") == original


@pytest.mark.parametrize("text", [
    "明天下午三点开会到点叫我一下", "明天三点开会，", "明天25:61开会，", "今天上午开会，", "下午三点开会，",
    "我半小时后开会，", "明天下午三点前交报告，", "明天下午三点不要开会，", "明天下午三点开会，不用",
    "明天下午三点开会，她会", "明天下午三点开会，老板说", "她说明天下午三点开会，",
    "明天下午三点转账，", "明天下午三点给王总发微信，", "明天下午三点删除文件，", "明天下午三点起床，",
    "如果明天下午三点开会，", "明天下午三点开会或者上课，", "明天下午三点开会，下午四点交报告，",
    "记录便笺：明天下午三点开会，", "请翻译明天下午三点开会，", "明天下午三点开会，\n",
])
def test_no_speculation_or_nested_commands(text):
    text += ALIAS
    assert lab.detect(text) is None and lab.normalize(text, ALIAS) == text


@pytest.mark.parametrize("text", ["「" + REQUEST + "」", REQUEST + "吗？", REQUEST + "？", REQUEST + "就行吗"])
def test_no_quotes_or_questions(text):
    assert lab.detect(text) is None and lab.normalize(text, ALIAS) == text


def test_invalid_alias_never_becomes_source_or_leaves_private_text(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("must reject before executing"))
    for alias in ("", "到点通知他", "不必到时通知我", ALIAS + "\n", "'; private='secret", "转账", None):
        assert not lab.allowed(alias)
        result = lab.build(alias)
        assert not result["ok"] and not lab.valid(result)
        assert not result["code"] and "secret" not in str(result)
        assert lab.normalize(REQUEST, alias) == REQUEST


def test_replay_uses_real_parser_in_clean_ephemeral_copy(monkeypatch):
    monkeypatch.setenv("FAIRY_TOKEN", "do-not-inherit")
    original = subprocess.run
    roots = []

    def audit(argv, **options):
        root = Path(options["cwd"])
        roots.append(root)
        assert "-I" in argv and "-B" in argv and not options.get("shell")
        assert 0 < options["timeout"] < 8 and "FAIRY_TOKEN" not in options["env"]
        assert not any(k.startswith("FAIRY_") for k in options["env"])
        assert (root / "fairy/chat_schedule.py").read_bytes() == Path(lab.__file__).with_name("chat_schedule.py").read_bytes()
        return original(argv, **options)

    monkeypatch.setattr(subprocess, "run", audit)
    result = lab.build(ALIAS)
    assert roots and all(not root.exists() for root in roots)
    assert result["ok"] and result["passed"] == result["total"] >= 10, result["summary"]
    assert lab.valid(json.loads(json.dumps(result)))
    assert result["diff"].count("new file mode") == 2 and "test_" in result["diff"]
    assert "secret" not in str(result)
    assert len(result["source_hash"]) == len(result["digest"]) == 64
    for field in result:
        assert not lab.valid({**result, field: None}), field
    assert not lab.valid(None)
    altered = {**result, "code": result["code"] + "\nprint('unexpected')"}
    altered["digest"] = hashlib.sha256(altered["code"].encode()).hexdigest()
    assert not lab.valid(altered)


def test_source_drift_and_no_receipt_both_block_release(tmp_path, monkeypatch):
    result = lab.build(ALIAS)
    for name in lab._SOURCES:
        (tmp_path / name).write_bytes((lab._ROOT / name).read_bytes())
    monkeypatch.setattr(lab, "_ROOT", tmp_path)
    assert lab.valid(result)
    # A parser that still accepts the rewrite but drops the write must fail.
    with (tmp_path / "chat_schedule.py").open("a", encoding="utf-8") as stream:
        stream.write("\n\ndef answer_if_requested(*args):\n    return None\n")
    assert not lab.valid(result)
    rejected = lab.build(ALIAS)
    assert 0 < rejected["passed"] < rejected["total"]
    assert not rejected["ok"] and not lab.valid(rejected)


@pytest.mark.parametrize("cause", ["timeout", "failure", "invalid", "fake_success"])
def test_subprocess_failure_does_not_publish_or_leak_diagnostics(cause, monkeypatch):
    def unavailable(*_, **kwargs):
        if cause == "timeout":
            raise subprocess.TimeoutExpired("sensitive", 1)
        if cause == "failure":
            raise OSError("sensitive")
        output = b"bad" if cause == "invalid" else b'{"passed":1,"total":1,"ok":true}'
        return subprocess.CompletedProcess([], 0, stdout=output, stderr=b"sensitive")
    monkeypatch.setattr(subprocess, "run", unavailable)
    result = lab.build(ALIAS)
    assert not result["ok"] and not lab.valid(result) and "sensitive" not in str(result)
