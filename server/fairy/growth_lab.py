"""Synthesize one bounded language rule, never execute database or model text."""
import difflib
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from .growth_probe import TOTAL


_ALIAS = re.compile(
    r"(?:请|记得|麻烦你)?(?:到点|到时候|到时)"
    r"(?:(?:叫|喊)我(?:一下|一声)|通知我(?:一下|一声)?|提醒一下我|提醒我一声)"
)
# This is the release boundary, not a general intent classifier. Only a closed
# set of personal activities, a single explicit time, and a separate command.
_HOUR = r"(?:0?[1-9]|1[01]|[一二两三四五六七八九]|十一?)点(?:半|一刻|三刻|[0-5]?[0-9]分)?"
_REQUEST = re.compile(
    r" *我?(?:(?:今天|明天|后天) *(?:(?:[01]?[0-9]|2[0-3])[:：][0-5][0-9]|"
    rf"(?:早上|上午|下午|晚上){_HOUR})|(?:明早|明晚|今早|今晚){_HOUR})"
    r" *[,，]? *(?:我(?:要|需要|得)|需要)?(?:去)?(?:开会|参会|开例会|参加(?:会议|培训)|培训|"
    r"喝水|吃饭|散步|运动|跑步|锻炼|打卡|上课|看书|读书|学习|复习|整理知识库|"
    r"(?:取|拿)快递|(?:交|提交|整理|写|准备)(?:资料|材料|作业|报告|周报|文件))"
    r" *[,，。;；] *(?P<alias>" + _ALIAS.pattern + r") *[。！!]? *"
)
_SOURCES = ("__init__.py", "expression.py", "persona.py", "store.py", "chat_reminders.py", "chat_schedule.py",
            "card_intent.py", "growth_lab.py", "growth_probe.py")
_ROOT = Path(__file__).parent
_RUN = "import sys; sys.path.insert(0, '.'); from fairy.growth_probe import main; main()"


def allowed(alias):
    return type(alias) is str and len(alias) <= 24 and bool(_ALIAS.fullmatch(alias))


def _match(text):
    if type(text) is str and len(text) <= 128:
        return _REQUEST.fullmatch(text)


def detect(text):
    match = _match(text)
    return match["alias"] if match else None


@lru_cache(maxsize=128)
def compile_rule(alias):
    """Trusted factory shared by the generated module and the in-process router."""
    if not allowed(alias):
        raise ValueError("invalid_reminder_suffix")

    def rewrite(text):
        match = _match(text)
        if not match or match["alias"] != alias:
            return text
        return text[:match.start("alias")] + "记得提醒我" + text[match.end("alias"):]

    return rewrite


def normalize(text, alias):
    return compile_rule(alias)(text) if allowed(alias) else text


def _snapshot():
    files = {}
    digest = hashlib.sha256()
    for name in _SOURCES:
        path = _ROOT / name
        if path.is_symlink() or not path.is_file():
            raise OSError("invalid_lab_source")
        data = files[name] = path.read_bytes()
        digest.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return files, digest.hexdigest()


def _module(alias):
    return "growth_rule_" + hashlib.sha256(alias.encode()).hexdigest()[:16]


def _generate(alias):
    # Alias is the only variable. Neither the user's request nor the model's
    # answer can enter the generated module, smoke test or child environment.
    module = _module(alias)
    code = (
        "from .growth_lab import compile_rule\n\n"
        f"ALIAS = {alias!r}\n"
        "normalize = compile_rule(ALIAS)\n"
    )
    tests = (
        f"from fairy.{module} import ALIAS, normalize\n\n\n"
        "def test_generated_rule():\n"
        "    assert normalize('明天08:30喝水，' + ALIAS) == '明天08:30喝水，记得提醒我'\n"
        "    assert normalize('明天08:30喝水，不用' + ALIAS) == '明天08:30喝水，不用' + ALIAS\n"
    )
    return code, tests


def _addition(path, contents):
    return (f"diff --git a/{path} b/{path}\nnew file mode 100644\n"
            + "".join(difflib.unified_diff([], contents.splitlines(keepends=True), "/dev/null", "b/" + path)))


def _report(alias, source_hash, code, tests, passed, summary):
    module = _module(alias)
    diff = (_addition(f"server/fairy/{module}.py", code) + _addition(f"tests/test_{module}.py", tests)) if code else ""
    report = dict(alias=alias, source_hash=source_hash, code=code, tests=tests, diff=diff,
                  ok=passed == TOTAL, passed=passed, total=TOTAL, summary=summary)
    encoded = json.dumps(report, sort_keys=True, ensure_ascii=False).encode()
    report["digest"] = hashlib.sha256(encoded).hexdigest()
    return report


def _summary(passed):
    if passed == TOTAL:
        return f"隔离验证通过 {passed} 项，已核对单次提醒的时间、内容和拒绝误触发的行为。"
    return f"隔离验证仅通过 {passed} / {TOTAL} 项，保留原规则。"


def _evaluate(alias, files, code, tests):
    with tempfile.TemporaryDirectory(prefix="fairy-growth-") as work:
        root = Path(work)
        package = root / "fairy"
        package.mkdir()
        for name, data in files.items():
            (package / name).write_bytes(data)
        module = _module(alias)
        (package / f"{module}.py").write_text(code, encoding="utf-8")
        (root / "tests").mkdir()
        (root / "tests/__init__.py").touch()
        (root / f"tests/test_{module}.py").write_text(tests, encoding="utf-8")
        outcome = subprocess.run(
            [sys.executable, "-I", "-B", "-X", "utf8", "-c", _RUN], cwd=root,
            env={"HOME": work, "TMPDIR": work, "PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            check=True, timeout=6, close_fds=True,
        )
        checks = json.loads(outcome.stdout)
        if type(checks) is not list or len(checks) != TOTAL or not all(type(c) is bool for c in checks):
            raise ValueError("invalid_probe_result")
        return sum(checks)


def build(alias):
    if not allowed(alias):
        return _report("", "", "", "", 0, "仅支持明确的本人提醒短语。")
    code, tests = _generate(alias)
    try:
        files, source_hash = _snapshot()
        passed = _evaluate(alias, files, code, tests)
    except subprocess.TimeoutExpired:
        return _report(alias, "", code, tests, 0, "隔离验证超时，保留原规则。")
    except (OSError, ValueError, subprocess.SubprocessError):
        return _report(alias, "", code, tests, 0, "未能完成隔离验证，保留原规则。")
    return _report(alias, source_hash, code, tests, passed, _summary(passed))


def valid(result):
    """Require the exact successful artifact from the same source revision."""
    if (type(result) is not dict or result.get("ok") is not True or not allowed(result.get("alias"))
            or type(result.get("passed")) is not int or type(result.get("total")) is not int):
        return False
    try:
        _, source_hash = _snapshot()
    except OSError:
        return False
    alias = result["alias"]
    return result == _report(alias, source_hash, *_generate(alias), TOTAL, _summary(TOTAL))
