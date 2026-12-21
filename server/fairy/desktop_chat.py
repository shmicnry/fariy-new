"""Owner desktop commands. Only literal requests can enter the existing approval queue."""
import re
import unicodedata
from typing import NamedTuple

from fastapi import HTTPException
from sqlalchemy import func, tuple_

from . import desktop_control, home, home_tasks, initiative
from .home_desktop import _APPLICATIONS, _LOCALIZED, _TARGETS, allowed_target
from .mac_bridge import application_grants
from .service import fail
from .store import Record, view


class Command(NamedTuple):
    op: str
    action: str = ""
    application: str = ""
    control: str = ""
    activity: str = "desktop"
    steps: tuple = ()
    condition: str = ""
    practice: tuple = ()
    targets: tuple = ()
    document: str = ''


_APPS = {
    alias.replace(" ", "").casefold(): name
    for name in _APPLICATIONS if name != "WeChat"
    for alias in (name, _LOCALIZED.get(name, name))
}
_APPS["chrome"] = "Google Chrome"
_MAC = r"(?:后端)?mac(?:mini)?"
_NO_CHANGE = "没有改动。只能修改本话题上一条仍待确认或排队、且状态未变的 Mac 任务。"
_PAUSED = "你已接管 Mac。请先解除接管，再告诉我要做什么。"
_SETTINGS = "请在「Fairy 的家」确认这台 Mac，开启居家活动、桌面操作和「操作应用」，并检查 Mac 执行授权。"


def parse(text):
    if not text or len(text) > 180 or "\n" in text or "\r" in text:
        return None
    raw = unicodedata.normalize("NFKC", text).strip().rstrip("。!")
    from . import desktop_workflow
    if document := re.fullmatch(r"(?:请)?(?:帮我)?在\s*(?:后端)?Mac\s*(?:mini)?\s*上?\s*"
                                r"(打开|交叉核对)共享文件「([^「」]*)」(.*)", raw, re.I):
        from .desktop_documents import valid_name
        verb, name, rest = document.groups()
        # Never substitute a normalized filename for what the owner typed.
        original = re.search(r"共享文件「([^「」]*)」", text)
        if not valid_name(name) or not original or original[1] != name:
            return Command("invalid_document")
        if verb == "交叉核对" and re.fullmatch("中的「[^「」]+」",rest):
            rest = "用查看器和编辑器核对"+rest[2:]
        group = desktop_workflow.parse("在Mac上"+rest.lstrip(", "))
        if (group and len(group)==2 and {slot.partition(" ")[0] for slot, _, _ in group} == {"查看器", "编辑器"}
                and all(goal in ("verify", "layout") for _, goal, _ in group)):
            return Command("enqueue", targets=group, document=name)
        return Command("invalid_document")
    if targets := desktop_workflow.parse(raw):
        return Command("enqueue", targets=targets)
    match = re.fullmatch(
        r"(?:请)?(?:帮我|给我)?在\s*(?:后端)?Mac(?:\s*mini)?\s*上?\s*(?:用\s*(.{1,90}?)|自己选应用)\s*(搜索|查找|播放|阅读|进入栏目)\s*(.{1,80})",
        raw, re.I)
    if match:
        name, verb, subject = match.groups()
        if desktop_workflow.compound_name(name):
            return None
        from . import software_engine
        goal = {"搜索":"find","查找":"find","播放":"play","阅读":"read","进入栏目":"navigate"}[verb]
        subject = subject.removeprefix("《").removesuffix("》").strip()
        if ((name is None or re.fullmatch(r"\w[\w -]*(?:\.[\w-]+)*", name)) and software_engine.subject_ok(subject)
                and not re.search(r"然后|接着|再帮我|并(?:且|帮我|删除|购买|发送)|[，,;；?!？]", subject)):
            return Command("enqueue", application=name or "", practice=(goal, subject))
        return None
    words = unicodedata.normalize("NFKC", text).strip().rstrip("。!").replace(" ", "").casefold()
    words = re.sub(r"^(?:fairy,?)?(?:请)?(?:帮我|给我)?", "", words)
    if re.fullmatch(rf"(?:我来接管{_MAC}(?:桌面)?|(?:暂停|停止)(?:操作{_MAC}|{_MAC}(?:桌面)?操作))", words):
        return Command("pause")
    if re.fullmatch(rf"解除{_MAC}(?:桌面)?接管", words):
        return Command("resume")
    if re.fullmatch(rf"(?:查看)?{_MAC}(?:桌面)?(?:操作进度|操作状态|状态|在做什么|在干什么)\??", words):
        return Command("status")
    if re.fullmatch(rf"取消刚才的{_MAC}任务", words):
        return Command("cancel")
    if re.fullmatch(rf"(?:取消|停止)(?:当前|正在执行的){_MAC}任务", words):
        return Command("stop")
    match = re.fullmatch(rf"(在{_MAC}上?|把(?:刚才的|当前){_MAC}任务改成)(.+)", words)
    if not match:
        return None
    prefix, instruction = match.groups()
    op = "redirect" if prefix.startswith("把当前") else "replace" if prefix.startswith("把") else "enqueue"
    if ready := re.fullmatch(r"准备好?(.+)", instruction):
        clauses = ["准备" + app for app in re.split("、|和|以及|,", ready[1])]
    elif re.fullmatch(r"打开[^,]+(?:和|以及|、)[^,]+", instruction):
        clauses = ["打开" + app for app in re.split("、|和|以及", instruction[2:])]
    else:
        clauses = re.split(r",?(?:然后再?|接着|最后再?|再)|,", instruction.removeprefix("先"))
    if not 1 <= len(clauses) <= 5:
        return None
    condition = ""
    if branch := re.fullmatch(r"如果(?:看到|有)(播放按钮|暂停按钮|数字键盘)(?:就|则)(打开.+)", clauses[-1]):
        condition, clauses[-1] = branch.groups()
    steps = tuple(_step(op, clause) for clause in clauses)
    if not all(steps):
        return None  # No partial execution of a compound statement.
    if condition:
        if len(steps) < 2 or steps[-2].action != "visual":
            return None
        if (steps[-2].application != "Calculator" if condition == "数字键盘" else steps[-2].activity != "douyin"):
            return None
        steps = steps[:-1] + (steps[-1]._replace(condition=condition),)
    if len(steps) == 1 and steps[0].action not in ("visual", "prepare", "watch", "point"):
        return steps[0]
    return Command(op, steps=steps)


def _step(op, clause):
    match = re.fullmatch(r"(打开|启动|核对|检查|点击|观察|看看|准备|连续观察|标出|指一下)(.+)", clause)
    if not match:
        return None
    verb, target = match.groups()
    if verb in ("标出", "指一下"):
        button = re.fullmatch(r"(?:计算器|calculator)的(?:按钮)?(ac|等号|[0-9+×÷.=-])", target)
        return Command(op, "point", "Calculator", button[1].upper().replace("等号", "=")) if button else None
    if verb == "点击":
        button = re.fullmatch(r"(?:计算器|calculator)的(?:按钮)?(ac|[0-9+×÷.=-])", target)
        return Command(op, "click", "Calculator", button[1].upper()) if button else None
    visual = verb in ("观察", "看看", "连续观察")
    if visual:
        target = re.sub(r"(?:的)?(?:当前)?(?:画面|窗口|界面)$", "", target)
    if verb in ("核对", "检查"):
        target = re.sub(r"(?:的)?(?:前台)?窗口$", "", target)
    action = ("watch" if verb == "连续观察" else "visual" if visual else "prepare" if verb == "准备" else
              "observe" if verb in ("核对", "检查") else "open")
    if target == "抖音":
        return Command(op, action, activity="douyin")
    if name := _APPS.get(target):
        if visual and name not in ("Calculator", "Chess"):
            return None
        return Command(op, action, name, activity="game" if visual and name == "Chess" else "desktop")
    if action in ("open", "observe") and re.fullmatch(r"[\w.+-]{1,90}",target):
        from .mac_bridge import installed_apps
        for app in installed_apps():
            if (app["name"].replace(" ", "").casefold() == target and
                    app["bundle_id"] not in ("com.tencent.xinWeChat", "com.apple.Terminal",
                                             "com.apple.ScriptEditor2", "com.apple.Automator")):
                return Command(op, action, app["name"])


def _previous_task(s, turn, data):
    # Don't search back past a different request, a hidden reply or a failed turn.
    last = s.scalar(home._rows("turn").where(
        func.coalesce(initiative.DATA["session_id"].astext, "legacy") == (data.get("session_id") or "legacy"),
        tuple_(Record.created_at, Record.id) < (turn.created_at, turn.id),
    ).limit(1))
    if not last or last.status != "completed":
        return None
    prior = view(last)
    route = prior.get("model_route") or {}
    if (not prior.get("owner_chat") or prior.get("hidden_roles") or route.get("provider") != "home"
            or not route.get("desktop_task")):
        return None
    return s.scalar(home_tasks._tasks().where(
        Record.id == route["desktop_task"], Record.revision == route["desktop_task_revision"],
        Record.status.in_(("awaiting_approval", "queued")), initiative.DATA["desktop"].astext == "true",
    ))


def _apply(db, s, turn, data, command, audio, route):
    op = command.op
    if op == "invalid_document" or (command.document and audio):
        return "未打开文件。请用文字指定 Fairy 共享目录下的文本文件和要核对的内容。"
    if op == "status":
        return desktop_control.spoken_status(s)
    if audio and op in ("resume", "replace", "cancel", "redirect", "stop"):
        return "这项变更请用文字发送，避免语音识别出错。本次没有改动。"
    paused, revision = desktop_control.state(s)
    if op != "pause" and data.get("desktop_command_revision") != revision:
        return "Mac 接管状态已变化，本次没有改动。请先核对当前状态。"
    if op in ("pause", "resume"):
        if op == "resume" and not paused:
            return "Mac 目前没有处于接管状态。没有重做旧任务。"
        result = desktop_control.change(db, s, op == "pause", revision)
        return result["summary"] if result["paused"] else "已解除 Mac 接管。不会重做旧任务，新的操作仍需符合授权。"
    if paused:
        return _PAUSED
    topic = data.get("session_id") or "legacy"
    if op in ("redirect", "stop"):
        from .desktop_voice import steer
        return steer(db, s, command, topic)
    prior = None
    if op in ("cancel", "replace"):
        prior = _previous_task(s, turn, data)
        if not prior:
            return _NO_CHANGE
        if op == "cancel":
            home_tasks._transition(db, s, prior, "cancel", "cancelled", approved=False, grant_id=None)
            return "已取消刚才的 Mac 任务。"
    reply, task = enqueue(db, s, command, topic, allow_grant=not audio and prior is None)
    if not task:
        return reply
    if prior:
        home_tasks._transition(db, s, prior, "cancel", "cancelled", approved=False, grant_id=None)
    route.update(desktop_task=task["id"], desktop_task_revision=task["revision"])
    return ("已取消原任务。" if prior else "") + reply


def enqueue(db, s, command, topic, *, allow_grant):
    from . import desktop_plan

    prefs = home.check_enabled(s)
    if command.targets:
        from . import desktop_workflow
        return desktop_workflow.enqueue(db, s, command.targets, topic, document=command.document)
    if command.practice:
        from . import software_skills
        goal, subject = command.practice
        application = command.application or software_skills.recommendations(s, prefs).get(goal)
        if not application:
            if goal == "find" and not software_skills.engine.RISK.search(software_skills.engine.norm(subject)):
                from . import desktop_workflow
                return desktop_workflow.enqueue(db,s,(("",goal,subject),),topic)
            return "还没有可复验的方法，请指明要使用的应用。", None
        spec = software_skills.SoftwarePractice(application=application, goal=goal, subject=subject)
        task = software_skills.enqueue(db, s, spec, topic=topic, typed=allow_grant and bool(command.application))
        state = "已按现有授权排队" if task["status"] == "queued" else "待确认，请在求助卡核对操作范围"
        return f"{application} 的软件练习{state}，还没有执行。", task
    config = s.scalar(home._rows("config", "active").limit(1))
    settings = view(config) if config else {}
    allowed = application_grants(settings)
    steps = []
    for step in command.steps or (command,):
        if not prefs.desktop_enabled or step.activity not in prefs.activities:
            if step.activity == "douyin":
                return "请在「Fairy 的家」检查桌面操作和「浏览抖音」授权。", None
            if step.activity == "game":
                return "请在「Fairy 的家」检查桌面操作和「玩游戏」授权。", None
            return _SETTINGS, None
        name = step.application
        if step.activity == "douyin":
            name = next((app for app in _TARGETS["douyin"] if allowed_target(app, app, allowed)), None)
            if not name:
                return "请先检查 Safari 或 Google Chrome 的 Mac 应用授权。本次没有改动任务。", None
        if name in _APPLICATIONS:
            permitted = allowed_target(name, name, allowed)
        else:
            from pathlib import Path
            permitted = step.action in ("open","observe") and any(
                grant == name or (grant.startswith("/") and Path(grant).stem == name) for grant in allowed)
        if not settings.get("mac_execute") or not permitted:
            return f"请先检查 Mac 执行开关和「{_LOCALIZED.get(name, name)}」的应用授权。本次没有改动任务。", None
        steps.append(dict(activity=step.activity, application=name, action=step.action, control=step.control))
        if step.condition:
            steps[-1]["condition"] = step.condition
    first = dict(steps[0])
    if first["action"] in ("prepare", "visual", "watch", "point"):
        first.update(action="observe", control="")
    body = home_tasks.HomeTaskInput(kind="activity", **first)
    installed = None
    if (allow_grant and settings.get("mac_installed_apps") and not command.steps
            and command.activity == "desktop" and command.action == "open"):
        from .mac_bridge import launch_identity
        installed = launch_identity(command.application)
    task = home_tasks._create(db, s, body, allow_grant=allow_grant and not command.steps,
                              desktop_steps=steps if command.steps else None, desktop_topic=topic,
                              installed_target=installed)
    title = " → ".join(desktop_plan.labels(steps))
    if task["status"] == "queued":
        return f"「{title}」已按现有授权排队，尚未执行。", task
    return f"「{title}」待确认，请在「Fairy 的家」核对授权请求。现在还没有执行。", task


def handle(db, s, turn, data):
    command = parse(data["text"])
    if not command:
        fail(422, "invalid_desktop_command")
    channel = data.get("cognition", {}).get("perception", {}).get("channel", "text")
    audio = data.get("media_type") == "audio" or channel != "text" or bool(data.get("asr_text"))
    route = {"provider": "home", "cloud_used": False}
    try:
        with s.begin_nested():
            reply = _apply(db, s, turn, data, command, audio, route)
    except HTTPException as exc:
        if exc.detail == "document_mismatch":
            reply = "共享文件不可用或不是支持的文本格式。没有启动应用。"
        else:
            reply = _PAUSED if exc.detail == "desktop_paused" else _SETTINGS
    return reply, route
