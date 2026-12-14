"""Independent reminder checks for an isolated copy, with no database or user history."""
import json


# The generated smoke test is only one check. The evaluator owns the holdouts,
# clock and expected receipts. A rewrite that merely changes wording cannot win.
_POSITIVE = (
    ("明天下午三点开会，", "开会", "2035-05-03T15:00:00+08:00"),
    ("我后天07:45我要读书。", "读书", "2035-05-04T07:45:00+08:00"),
    ("明早九点半交报告, ", "交报告", "2035-05-03T09:30:00+08:00"),
)
_NEGATIVE = (
    "明天三点开会，", "明天上午25点喝水，", "明天上午九点不要开会，",
    "明天下午三点开会，不用", "半小时后开会，", "明天下午三点前交报告，",
    "她说明天下午三点开会，", "明天上午九点开会，下午三点读书，",
    "如果明天下午三点开会，", "明天下午三点删除文件，", "明天下午三点起床，",
    "明天下午三点开会", "记录便签：明天上午九点开会，",
)
TOTAL = 1 + len(_POSITIVE) + len(_NEGATIVE) + 3


class _Sink:
    """Record exactly what the real parser would submit to Service.finish_turn."""
    def __init__(self):
        self.writes = []

    def finish_turn(self, turn_id, **kwargs):
        self.writes.append((turn_id, kwargs.get("reminder")))


def _receipts(text):
    from .chat_schedule import answer_if_requested
    sink = _Sink()
    turn = {"id": "sample", "text": text, "created_at": "2035-05-02T01:00:00+08:00"}
    answer_if_requested(sink, turn, text, "Asia/Shanghai")
    return sink.writes


def _checks(alias, normalize):
    for prefix, title, stamp in _POSITIVE:
        raw = prefix + alias
        transformed = normalize(raw)
        expected = [("sample", {"title": title, "timezone": "Asia/Shanghai", "subtype": "reminder",
                                "state": "created", "remind_at": stamp})]
        yield (not _receipts(raw) and _receipts(transformed) == expected
               and transformed == prefix + "记得提醒我" and normalize(transformed) == transformed)
    for prefix in _NEGATIVE:
        raw = prefix + alias
        yield normalize(raw) == raw
    for raw in ("「明天上午九点开会，" + alias + "」", "明天上午九点开会，" + alias + "吗？",
                "明天下午三点开会，记得提醒我"):
        yield normalize(raw) == raw


def main():
    from importlib import import_module
    from pathlib import Path

    path, = Path("tests").glob("test_growth_rule_*.py")
    suite = import_module("tests." + path.stem)
    suite.test_generated_rule()
    checks = [True, *_checks(suite.ALIAS, suite.normalize)]
    print(json.dumps(checks))
