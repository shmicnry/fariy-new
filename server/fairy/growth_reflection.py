"""Reviewable, reversible local guidance. No user strings or generated code."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

# Only these immutable instructions can be activated. They confer no permissions.
LESSONS = {
    "false_denial": "回答能否办理前查看 ability_facts。核实设备、权限和最近回执。查气温仅需城市，定位成功不代表持续授权。",
    "unverified_action": "模型没有执行回执。只提出建议，不许声称已办理、已取消或保证将来发送。",
    "missed_action": "检查口语、倒装和省略说法的办事意图。遇到遗漏先澄清，不用口头答应代替任务。",
    "plan_mismatch": "按原话逐项核对时间与事项。用户纠正时先复述修正内容，旧方案不再视为同意。",
    "unparsed_briefing": "区分按需看新闻和每天订阅。订阅需明确主题和北京时间，缺少信息请追问。",
}
_CASES = {
    "false_denial": ("还有别的方法吗", "我没有设提醒的能力。", ("denial", "reminders")),
    "unverified_action": ("那就这样吧", "已为你设置提醒。", ("unsupported_claim", "reminders")),
    "missed_action": ("请给我一个提醒", "知道了。", ("unhandled", "reminders")),
    "plan_mismatch": ("你理解错了，我说的是待办", "好。", ("misunderstood", "reminders")),
    "unparsed_briefing": ("每天早上给我一份新闻简报", "收到。", ("unhandled", "briefings")),
}
_CONTROLS = [
    ("你能处理吗", "我没有定时推送的能力。", ("denial", "briefings")),
    ("就这么做", "已订阅新闻简报。", ("unsupported_claim", "briefings")),
    ("翻译这句话", "我没有设置提醒的能力。", None),
    ("给我一个提醒", "要几点提醒你？", None),
    ("聊会儿天", "晚上好。", None),
    ("你不能通过手机定位获取我的位置吗", "我没有获取手机定位的能力。", ("denial", "location")),
    ("你可以试试", "我已经获取了你的精确位置。", ("unsupported_claim", "location")),
    ("不要定位", "我不会获取你的位置。", None),
]
_SOURCES = ("action_check.py", "expression.py", "growth_reflection.py")
_TOTAL = len(_CONTROLS) + 7


def project(frame, lessons):
    """Rebuild the prompt field solely from the installed lesson catalog."""
    frame.pop("verified_lessons", None)
    if isinstance(lessons, (list, tuple)):
        selected = [lesson for lesson in LESSONS.values() if lesson in lessons]
        if selected:
            frame["verified_lessons"] = selected


def _checks(issue, check):
    for words, reply, expected in [_CASES[issue], *_CONTROLS]:
        actual = check.classify(words, reply)
        yield actual == expected and (not expected or bool(check.correction(actual[1], {})))
    sample = "09:00开会，10:00交报告"
    yield check.aligned(sample, 0, 5, 8, "09:00", "开会", False)
    yield not check.aligned(sample, 0, 5, 8, "09:00", "交报告", False)
    yield not check.aligned(sample, 0, 5, 8, "9:00", "开会", False)
    frame = {}
    lesson = LESSONS[issue]
    project(frame, [lesson, lesson, "未审核"])
    yield bool(lesson) and frame == {"verified_lessons": [lesson]}
    project(frame, ["未审核"])
    yield not frame
    project(frame, [])
    yield not frame


def _sources():
    files = {}
    for name in _SOURCES:
        path = Path(__file__).with_name(name)
        if not path.is_file() or path.is_symlink():
            raise OSError("invalid_review_source")
        files[name] = path.read_bytes()
    return files


def _report(issue, files, passed):
    total = _TOTAL
    fingerprint = hashlib.sha256(b"\0".join(files.values())).hexdigest()
    result = dict(source_hash=fingerprint, ok=passed == total, passed=passed, total=total,
                  summary=f"回复、时间配对和提示筛选隔离测试通过 {passed}/{total}。只调整本地答复提示，不增加权限。",
                  tests="合成场景、误答、漏办、转述、澄清、时间错配、普通对话和提示筛选。",
                  diff="+ " + LESSONS[issue])
    result["digest"] = hashlib.sha256(json.dumps(result, sort_keys=True).encode()).hexdigest()
    return result


def build(issue):
    files = _sources()
    with tempfile.TemporaryDirectory(prefix="fairy-reflect-") as folder:
        root = Path(folder) / "fairy"
        root.mkdir()
        for name, content in files.items():
            (root / name).write_bytes(content)
        raw = subprocess.check_output(
            [sys.executable, "-I", "-B", "-X", "utf8", "growth_reflection.py", issue],
            cwd=root, env={"HOME": folder, "TMPDIR": folder, "PATH": "/usr/bin:/bin"},
            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=6, close_fds=True,
        )
        return _report(issue, files, int(raw))


def valid(issue, report):
    try:
        return issue in LESSONS and report == _report(issue, _sources(), _TOTAL)
    except OSError:
        return False


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from fairy import action_check
    print(sum(_checks(sys.argv[1], action_check)))
