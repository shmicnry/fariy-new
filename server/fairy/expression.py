"""Compose a factual clarification from trusted labels, never model or user prose."""
from dataclasses import asdict, dataclass, replace
from typing import Literal


@dataclass(frozen=True)
class Gap:
    state: Literal["missing", "uncreated", "unverified", "unsaved", "unchanged"]
    subject: str
    fields: tuple[str, ...] = ()
    via: str = ""
    reason: str = ""
    resend: str = ""

    @classmethod
    def from_checks(cls, state, subject, checks: dict[str, bool], *, reason=""):
        """Only field labels and validation outcomes cross this boundary."""
        if not all(type(value) is bool for value in checks.values()):
            raise TypeError("expected_field_checks")
        fields = tuple(label for label, verified in checks.items() if not verified)
        return cls(state, subject, fields, reason=reason) if fields else None

    def step(self, *, spoken=False):
        fields = list(dict.fromkeys(self.fields))
        options = []
        if fields:
            names = "、".join(fields[:-1]) + "和" + fields[-1] if len(fields) > 1 else fields[0]
            if self.resend:
                options.append(f"补充{names}后重发{self.resend}")
            else:
                options.append(("说下" if spoken else "告诉我") + names)
        if self.via:
            options.append(("用" + self.via + "发给我") if self.state == "missing" else "检查" + self.via)
        return "或".join(options)

    def say(self, *, spoken=False):
        if self.state == "missing":
            fact = "还没收到" + self.subject
        elif self.state == "uncreated":
            fact = self.subject + "还没建卡"
        elif self.state == "unverified":
            fact = "暂时无法核实" + self.subject
        elif self.state == "unsaved":
            fact = self.subject + "还没保存"
        elif self.state == "unchanged":
            fact = self.subject + "还没改动"
        else:
            raise ValueError("unsupported gap state")
        if self.reason:
            fact += "，" + self.reason
        step = self.step(spoken=spoken)
        if not step:
            return fact + "。"
        return fact + ("，" if spoken else "。请") + step + "。"

    def record(self):
        return asdict(self)


def batch_gap(subject, need, item=None, *, state="uncreated"):
    """A rejected batch has no saved draft. A bare answer cannot complete it."""
    gap = need if isinstance(need, Gap) else Gap(state, subject, (need,))
    if gap.state == "unverified":
        return gap
    reason = f"第 {item} 项{gap.reason or '信息不全'}" if item else gap.reason
    return replace(gap, state=state, subject=subject, reason=reason, resend="整份清单")


POSITION = Gap("missing", "你手机的定位", via="iPhone 聊天的「＋ → 位置」")
CITY = Gap("missing", "所在城市", ("城市名",))
SCHEDULE = Gap("uncreated", "提醒", ("日期", "时间", "提醒内容"))
ZONE = Gap("unverified", "设备时区", via="设备的时区设置")
