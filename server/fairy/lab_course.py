"""Plan from live affordances. Only the guest can act. The witness stays on the host."""

import hashlib
from collections import deque
from dataclasses import dataclass

FORMATS = {
    "txt": "纯文本",
    "rtf": "富文本",
    "csv": "表格",
    "pdf": "PDF",
    "html": "网页",
    "md": "Markdown",
    "png": "图片",
    "jpg": "照片",
}
ACTIONS = {"inspect": "只读核对文档", "copy": "提取内容", "select": "选择内容", "paste": "替换样本", "undo": "撤销替换"}
PHASES = {
    "explore": "探索",
    "verify": "换样复验",
    "transfer": "迁移",
    "repair": "重新探索",
    "review": "定期复核",
    "extend": "组合练习",
}
GUEST_BLOCKS = {"permission", "focus", "dialog", "binding", "unavailable", "clock"}
REASONS = {
    "permission": "虚拟 Mac 的控制权限需要本人确认，其他应用仍可继续",
    "focus": "前台进程变更，已停止操作",
    "dialog": "发现对话框或受保护控件，已停止操作",
    "binding": "未能确认测试文档所属窗口，未发送输入",
    "unavailable": "可用控件发生变化，等待换样复核",
    "clock": "未能核实客体时钟与回执时限",
    "source": "安装来源不可用或校验失败，等待复核",
    "install": "虚拟机未确认安装或格式，已停止尝试",
    "guard": "已让出资源或授权已变化",
    "guest": "虚拟机尚未就绪",
    "busy": "资源不足或练习环境占用中",
    "ambiguous": "控件不唯一或出现阻碍",
    "unknown": "结果待核实，停止重试",
    "mismatch": "独立核验未通过",
    "expired": "上次练习中断",
    "unsupported": "没有足够的可验证操作",
}


class Stopped(Exception):
    def __init__(self, code):
        self.code = code if code in REASONS else "unknown"
        super().__init__(self.code)


def title(fmt, objective):
    return FORMATS[fmt] + (" · 替换并核对撤销结果" if objective == "restore" else " · 提取并校验内容")


@dataclass(frozen=True)
class State:
    selected: bool = False
    verified: bool = False
    changed: bool = False
    restored: bool = False


def simulate(state, op):
    if op == "select" and not state.selected:
        return State(True, state.verified, state.changed, state.restored)
    if op in ("copy", "inspect") and not state.verified and not state.changed:
        return State(state.selected, True, False, state.restored)
    if op == "paste" and state.selected and state.verified and not state.restored:
        return State(False, False, True, False)
    if op == "undo" and state.changed:
        return State(False, False, False, True)


def satisfied(state, objective):
    return state.verified and (objective == "capture" or state.restored)


def choose(state, allowed, objective, prior, tried):
    """Search short predicted paths. Only the first operation is bound to a live menu."""
    order = list(ACTIONS)
    if prior in order:
        order.remove(prior)
        order.insert(0, prior)
    queue = deque([(state, [])])
    seen = {state}
    while queue:
        start, path = queue.popleft()
        for op in order:
            if not path and (op not in allowed or (state, op) in tried):
                continue
            nxt = simulate(start, op)
            if not nxt or nxt in seen:
                continue
            route = path + [op]
            if satisfied(nxt, objective):
                return route[0]
            seen.add(nxt)
            queue.append((nxt, route))
    raise Stopped("unsupported")


def solve(surface, objective, sample, prior, check, *, probe_edit=False):
    if objective not in ("capture", "restore"):
        raise Stopped("unsupported")
    expected = hashlib.sha256(sample.encode()).hexdigest()
    state = State()
    method, tried = [], set()
    previous = "open"
    repaired = False
    reused = 0
    changed = False
    pending = None
    for _ in range(13):
        check()
        frame = surface.step(previous)
        check()
        if not isinstance(frame, dict):
            raise Stopped("ambiguous")
        if cause := frame.get("blocked"):
            raise Stopped(cause if isinstance(cause, str) and cause in GUEST_BLOCKS else "ambiguous")
        allowed = frame.get("available")
        if (
            not isinstance(allowed, list)
            or not all(isinstance(v, str) and v in ACTIONS for v in allowed)
            or len(allowed) != len(set(allowed))
        ):
            raise Stopped("ambiguous")
        if objective == "restore":
            allowed = [op for op in allowed if op != "inspect"]
        selected = frame.get("selected") is True
        if previous == "observe":
            if selected != state.selected or frame.get("changed") is not state.changed:
                raise Stopped("unknown")
            if pending and pending not in allowed:
                if pending != "copy" or "inspect" not in allowed:
                    raise Stopped("unsupported")
                repaired = True
            pending = None
        elif previous == "inspect":
            if frame.get("digest") != expected or frame.get("changed"):
                raise Stopped("mismatch")
            state = State(selected, True)
        elif previous == "copy":
            if frame.get("digest") != expected:
                if frame.get("digest") is not None or selected:
                    raise Stopped("mismatch")
                repaired = True
                method.pop()
            else:
                state = State(selected, True, False, state.restored)
        elif previous == "paste":
            if frame.get("changed") is not True:
                raise Stopped("unknown")
            state = State(False, False, True, False)
            changed = True
        elif previous == "undo":
            if frame.get("changed") is not False:
                raise Stopped("unknown")
            state = State(False, False, False, True)
        else:
            state = State(
                selected or previous == "select" and "copy" in allowed,
                state.verified,
                state.changed,
                state.restored,
            )
        if satisfied(state, objective):
            if (
                probe_edit
                and objective == "capture"
                and previous == "copy"
                and selected
                and "paste" not in allowed
            ):
                # A read-only document is still a valid capture. Look once for
                # an editing affordance without trying an edit.
                previous = "observe"
                continue
            return dict(
                method=method,
                repaired=repaired,
                reused=reused,
                changed=changed,
                attempts=len(tried),
                editable=selected and "paste" in allowed,
            )
        # Menus can lag a confirmed selection, copy or edit. Never replay the
        # operation to refresh a control, or proceed if the document changed.
        if previous == "select" and selected and not state.verified:
            pending = "copy"
        elif previous == "copy" and selected and state.verified:
            pending = "paste"
        elif previous == "paste":
            pending = "undo"
        if pending and pending not in allowed:
            previous = "observe"
            continue
        pending = None
        hint = prior[len(method)] if len(method) < len(prior) else None
        # Prefer extraction through the editing controls when testing for editability.
        if probe_edit and "inspect" in allowed and ("copy" in allowed or (not state.selected and "select" in allowed)):
            allowed = [op for op in allowed if op != "inspect"]
        op = choose(state, allowed, objective, hint, tried)
        if hint and hint != op:
            repaired = True
        if hint == op:
            reused += 1
        tried.add((state, op))
        method.append(op)
        previous = op
    raise Stopped("unsupported")
