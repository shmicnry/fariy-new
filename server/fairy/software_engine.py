"""Bounded exploration over live, scoped controls. No action script or saved coordinates."""

from collections import Counter
from dataclasses import dataclass
import hashlib
import math
import re
import time
import unicodedata

from fastapi import HTTPException

from .service import fail

GOALS = {"find": "搜索", "navigate": "进入栏目", "play": "播放", "read": "打开阅读"}
PROOFS = {
    "found": "已找到同名结果",
    "selected": "已核对目标栏目",
    "playing": "已核实播放进度",
    "opened": "已核对正文页",
}
METHODS = {
    "explore": "探索栏目",
    "query": "填写搜索词",
    "submit": "提交搜索",
    "select": "选择目标",
    "reveal": "展开入口",
    "play": "启动播放",
}
EFFECTS = {
    **PROOFS,
    "search": "出现搜索框",
    "target": "出现指定目标",
    "bound": "已选中目标",
    "entered": "已核对搜索词",
    "panel": "当前栏目已改变",
    "unconfirmed": "未核实单步变化",
}
MAX_ACTIONS = 10
# Only low-impact, task-related operations. No arbitrary buttons, keyboard or shell.
RISK = re.compile(
    r"删除|清空|发送|授权|允许|密码|验证码|登录|支付|付款|购买|订阅|共享|发布|下载|上传|确认|交易|设置|安装|同意|"
    r"退出|注销|保存|转账|导出|执行|运行|下一步|修改|移除|粘贴|凭证|账号|隐私|账户|抹掉|关机|通讯录|拒绝|取消|重置|转发|关闭|注册|续费|开通|"
    r"delete|send|payment|pay|buy|install|confirm|password|login|signin|allow|accept|share|authorize|subscribe|"
    r"erase|quit|reset|deny|close|logout|cancel|forward|register|activate|remove|settings|upload|download|export|submit|save|publish|unsafe|account|credential|permission|checkout|purchase"
)
REVEAL = {
    "搜索",
    "查找",
    "search",
    "find",
    "目录",
    "分类",
    "浏览",
    "资料库",
    "library",
    "browse",
    "导航",
    "contents",
    "catalog",
    "目录列表",
    "菜单",
    "menu",
    "筛选",
    "filter",
    "帮助",
    "help",
    "主页",
    "home",
}
PLAY = {"播放", "开始播放", "继续播放", "play", "playvideo", "resume", "startplayback", "▶", "播放视频"}
PAUSE = {"暂停", "暂停播放", "pause", "pausevideo", "暂停视频", "⏸"}
CLICK = {"button", "tab", "row", "menu", "link"}


def norm(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def subject_ok(value):
    return (
        isinstance(value, str)
        and 0 < len(value) <= 80
        and value.isprintable()
        and not re.search(r"(?i)://|www\.|@|[\\/<>|$\x60]|[0-9]{7,}|验证码|口令|密码|token=|api.key", value)
        and bool(norm(value))
    )


def signature(text):
    return hashlib.sha256(norm(text).encode()).hexdigest()[:24]


def blocked(nodes):
    for n in nodes:
        name = norm(n["name"])
        if re.search(r"安全验证|请完成验证|输入验证码|captcha|verifyyouridentity", name):
            return "verification_required"
        if re.search(r"扫码登录|请先登录|登录后|signinrequired|logintocontinue|signintocontinue", name):
            return "login_required"
        if re.search(r"付费观看|购买后|开通会员|订阅后|subscriptionrequired|purchaseaccess", name):
            return "payment_required"
        if n["role"] in ("dialog", "secure", "alert"):
            return "unsafe_focus"


def elapsed(nodes):
    """Only a unique playback clock/slider can establish progress."""
    clocks, positions = [], []
    for node in nodes:
        if node["role"] == "text":
            match = re.fullmatch(r"(?:(\d{1,2}):)?([0-5]?\d):([0-5]\d)(?:\s*/.*)?", node["name"])
            if match:
                clocks.append(3600 * int(match[1] or 0) + 60 * int(match[2]) + int(match[3]))
        if node["role"] == "progress" and (node.get("mediaTime") is True or re.search(
            r"播放|时间|进度|playback|elapsed|timeline|seek|scrub|position", norm(node["name"])
        )):
            try:
                pos = float(node["value"])
                if math.isfinite(pos) and pos >= 0:
                    positions.append((norm(node["name"]), pos))
            except (ValueError, TypeError, KeyError):
                pass
    if len(positions) > 1:
        return None
    if len(positions) == 1:
        return positions[0]
    return ("clock", clocks[0]) if len(clocks) == 1 else None


@dataclass
class Option:
    op: str
    method: str
    node: dict

    @property
    def key(self):
        # Subject and user-entered text are rebound for every task.
        return dict(
            method=self.method,
            role=self.node["role"],
            hint="" if self.method == "select" else signature(self.node["name"]),
        )


def options(nodes, goal, query, seen, bound):
    names = Counter((n["role"], norm(n["name"])) for n in nodes if n.get("enabled", True))
    for n in nodes:
        role, name = n["role"], norm(n["name"])
        if not name or RISK.search(name) or not n.get("enabled", True) or names[role, name] != 1:
            continue
        candidate = None
        if role == "search" and not seen and not n.get("value"):
            candidate = Option("fill", "query", n)
        elif role == "search" and n.get("value") == "match" and not bound:
            candidate = Option("submit", "submit", n)
        elif role in CLICK and not n.get("selected"):
            if name == query and not bound and goal != "find":
                candidate = Option("press", "select", n)
            elif bound and goal == "play" and name in PLAY:
                candidate = Option("press", "play", n)
            elif not bound and name in REVEAL:
                candidate = Option(
                    "press", "submit" if seen and name in ("搜索", "search", "查找", "find") else "reveal", n
                )
            elif not bound and role == "tab" and len(name) <= 32 and subject_ok(n["name"]):
                candidate = Option("press", "explore", n)
        if candidate:
            yield candidate


def choose(candidates, expected, rank):
    # The goal determines which actions are possible even with a corrupt saved method.
    priority = {"play": 0, "select": 1, "query": 2, "submit": 3, "reveal": 4, "explore": 5}
    score = min(priority[c.method] for c in candidates)
    best = [c for c in candidates if priority[c.method] == score]
    if expected:
        # A visible target/search field is stronger than the remembered route to it.
        matched = [c for c in best if c.key == expected]
        if len(matched) == 1:
            return matched[0], "reuse"
        similar = [c for c in best if c.method == expected["method"] and c.node["role"] == expected["role"]]
        if len(similar) == 1:
            return similar[0], "adapt"
    if len(best) > 1 and score >= 4 and rank:
        chosen = rank([c.node["name"] for c in best])
        if type(chosen) is int and 0 <= chosen < len(best):
            return best[chosen], "plan"
    if len(best) > 1 and score < 4:
        fail(409, "skill_ambiguous")
    return best[0], "plan"


def solve(surface, goal, subject, check, route=(), *, rank=None, progress=None):
    if goal not in GOALS or not subject_ok(subject):
        fail(422, "invalid_skill_goal")
    query = norm(subject)
    steps, effects, tried = [], [], set()
    attempts = reused = repairs = stale = observations = 0
    window = clock = None
    seen = played = False
    deadline = time.monotonic() + 65
    cursor = 0
    visual_checked = False

    def finish(proof):
        check()
        if effects:
            effects[-1] = proof
        return dict(
            proof=proof,
            route=steps,
            effects=effects,
            attempts=attempts,
            reused=reused,
            repairs=repairs,
            observations=observations,
        )

    waits = 0
    while observations < 35 and time.monotonic() < deadline:
        check()
        generation = getattr(surface, "recoveries", 0)
        frame = surface.observe()
        if getattr(surface, "recoveries", 0) > generation:
            # Old node handles, playback samples and coordinates are no longer evidence.
            window, clock, visual_checked = None, None, False
            repairs += 1
        observations += 1
        check()
        if not window:
            window = frame["window"]
        if not window or frame["window"] != window:
            fail(409, "focus_mismatch")
        nodes = frame["nodes"]
        if why := blocked(nodes):
            fail(409, why)
        if frame.get("truncated") or len(nodes) > 180:
            fail(409, "skill_ambiguous")
        same = [n for n in nodes if norm(n["name"]) == query and n["role"] != "search"]
        subjects = [n for n in same if n.get("selected") or n["role"] == "heading"]
        if len(subjects) > 1 or (
            goal == "play" and sum(n["role"] == "button" and norm(n["name"]) in PAUSE for n in nodes) > 1
        ):
            fail(409, "skill_ambiguous")
        bound = bool(subjects)
        # Observe what the last action exposed. Store semantic effects, never page content.
        if effects:
            if bound:
                effects[-1] = "bound"
            elif same:
                effects[-1] = "target"
            elif any(n["role"] == "search" and n.get("value") == "match" for n in nodes):
                effects[-1] = "entered"
            elif any(n["role"] == "search" for n in nodes):
                effects[-1] = "search"
            elif any(n.get("selected") and signature(n["name"]) == steps[-1]["hint"] for n in nodes):
                effects[-1] = "panel"
        if goal == "find" and any(n["role"] in ("row", "link", "heading", "text", "button") for n in same):
            return finish("found")
        if goal == "navigate" and bound:
            return finish("selected")
        if (
            goal == "read"
            and bound
            and subjects[0]["role"] == "heading"
            and any(n["role"] == "text" and len(n["name"]) >= 12 and norm(n["name"]) != query for n in nodes)
        ):
            return finish("opened")
        if goal == "play" and bound and any(norm(n["name"]) in PAUSE and n["role"] == "button" for n in nodes):
            sample = elapsed(nodes)
            if (clock and sample and sample[0] == clock[0] and sample[1] > clock[1]
                    and (sample[0] != "clock" or sample[1] - clock[1] <= 3)):
                return finish("playing")
            # Some accessible sliders cache the time until focused. Never compare a
            # fresh value to the stale baseline, or sample playback we did not start.
            if sample and sample == clock and steps and steps[-1]["method"] == "play" and observations <= 33:
                readers = [n for n in nodes if n["role"] == "progress" and norm(n["name"]) == sample[0]]
                refresh = getattr(surface, "sample_progress", None)
                if refresh and len(readers) == 1 and readers[0].get("enabled", True):
                    fresh = []
                    for i in range(2):
                        if i:
                            time.sleep(0.32)
                        check()
                        if time.monotonic() >= deadline:
                            fail(409, "skill_unverified")
                        value = refresh(readers[0])
                        observations += 1
                        check()
                        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                            fail(409, "skill_unverified")
                        fresh.append(value)
                    if fresh[1] > fresh[0]:
                        return finish("playing")
                    fail(409, "skill_unverified")
            clock, played = sample, True
        else:
            clock = None
        if any(n["role"] == "search" and n.get("value") == "occupied" for n in nodes):
            fail(409, "unsafe_focus")
        if attempts >= MAX_ACTIONS or played:
            choices = []
        else:
            choices = [
                c for c in options(nodes, goal, query, seen, bound) if tuple(c.key.values()) not in tried
            ]
        if not choices and goal == "find" and not visual_checked and not seen and waits:
            match = getattr(surface, "match_visible", None)
            if match:
                visual_checked = True
                check()
                verified = match(window, subject)
                check()
                if verified is True:
                    return finish("found")
        if not choices or (steps and waits < 1 and steps[-1]["method"] in ("query", "select", "submit")):
            if waits >= (6 if played else 2):
                break
            waits += 1
            time.sleep(0.25 if played else 0.12)
            continue
        waits = 0
        expected = route[cursor] if cursor < len(route) else None
        choice, mode = choose(choices, expected, rank)
        if progress:
            progress(attempts, mode)
        if time.monotonic() >= deadline:
            break
        check()
        try:
            surface.perform(window, choice.op, choice.node, subject if choice.op in ("fill", "submit") else "")
        except HTTPException as err:
            if err.detail == "stale_control" and stale < 2:
                stale += 1
                continue
            if err.detail == "control_unsupported":
                tried.add(tuple(choice.key.values()))
                continue
            raise
        attempts += 1
        if expected:
            reused += int(mode == "reuse")
            repairs += int(mode != "reuse")
            if mode == "reuse" or choice.method == expected["method"]:
                cursor += 1
        tried.add(tuple(choice.key.values()))
        # Trying another sibling replaces the ineffective tab in the candidate route.
        if (
            choice.node["role"] == "tab"
            and steps
            and steps[-1]["role"] == "tab"
            and any(n["role"] == "tab" and signature(n["name"]) == steps[-1]["hint"] for n in nodes)
        ):
            if cursor and route[cursor - 1] == steps[-1]:
                reused = max(0, reused - 1)
                repairs += 1
            steps.pop()
            effects.pop()
        steps.append(choice.key)
        effects.append("unconfirmed")
        seen |= choice.op == "fill"
        played |= choice.method == "play"
        check()
        time.sleep(0.12)
    fail(409, "skill_unverified")
