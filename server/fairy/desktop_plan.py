"""Finite owner-approved desktop plans. Neither pixels nor model text can add steps."""
from time import sleep

from fastapi import HTTPException

from . import desktop_control, desktop_vision
from .home_desktop import HomeDesktop, _LOCALIZED
from .service import fail

_CONDITIONS = {"播放按钮": "play", "暂停按钮": "pause", "数字键盘": "keypad"}


def labels(steps):
    result = []
    for step in steps:
        name = step["application"]
        target = f"抖音（{name}）" if step["activity"] == "douyin" else _LOCALIZED.get(name, name)
        prefix = f"仅在看到{step['condition']}时" if step.get("condition") else ""
        result.append(prefix + {
            "open": f"打开{target}",
            "observe": f"核对{target}前台窗口",
            "click": f"点击计算器按钮「{step['control']}」",
            "prepare": f"核对{target}，需要时打开并复核",
            "visual": f"观察{target}窗口（本机采样 2 至 3 次）",
        }[step["action"]])
    return result


def execute(home, rid, steps, status, check, before_dispatch):
    if status.get("desktop_guard") is not True:
        fail(409, "desktop_guard_required")
    if any(step["action"] == "prepare" for step in steps) and status.get("desktop_prepare") is not True:
        fail(409, "desktop_guard_required")
    if any(step["action"] == "visual" for step in steps):
        if status.get("desktop_vision") is not True:
            fail(409, "desktop_vision_required")
        if status.get("screen_recording_permission") is not True:
            fail(403, "screen_recording_permission_required")

    def report(stage, completed, **extra):
        desktop_control.progress(home.db, rid, stage, completed, len(steps), **extra)

    proofs = []
    controls = ()
    for index, step in enumerate(steps):
        if step.get("condition") and _CONDITIONS[step["condition"]] not in controls:
            fail(409, "visual_condition_unmet")
        controls = ()
        kind, app, action = step["activity"], step["application"], step["action"]
        # Each observation sequence owns a fresh private window binding.
        desktop = HomeDesktop(home, require_idle=True, before_dispatch=before_dispatch)

        def perform(op, **kwargs):
            check()
            return desktop.perform(kind, op, application=app, **kwargs)

        report({"visual": "scanning", "prepare": "observing", "open": "opening",
                "observe": "observing", "click": "acting"}[action], index)
        if action == "visual":
            previous = None
            for sample in range(1, 4):
                state = perform("scan", visual=True)["visual_state"]
                check()
                stable = state == previous and bool(state["controls"] or state["regions"])
                report("scanning", index, vision=desktop_vision.summary(state, sample, stable))
                if stable:
                    controls = state["controls"]
                    break
                if sample == 3:
                    fail(409, "visual_unstable")
                previous = state
                sleep(0.5)
            proof = "visual_verified"
        elif action == "prepare":
            # Only an observed absence may trigger the approved launch.
            try:
                proof = perform("observe", prepare_probe=True)["verification"]
            except HTTPException as exc:
                if exc.status_code != 409 or exc.detail not in ("target_not_frontmost", "application_not_running"):
                    raise
                report("opening", index)
                perform("open")
                report("verifying", index)
                perform("observe")
                proof = "opened_and_verified"
        else:
            proof = perform(action, **({"control": step["control"]} if action == "click" else {}))["verification"]
        proofs.append(proof)
        report("verifying", index + 1)
    return {"verification": "desktop_plan_verified", "step_receipts": proofs,
            "summary": f"已完成 {len(steps)} 步 Mac 操作。"}


def describe(task, activity, info, revision):
    """Project only fixed action labels, counts and locally redacted observations."""
    from .store import view

    if activity:
        steps = info.get("desktop_labels")
        state = activity.status
        done = info.get("desktop_completed", 0)
        vision = (info.get("desktop_vision")
                  if info.get("desktop_revision") == revision and not info.get("desktop_stop")
                  and (state in ("running", "completed")
                       or info.get("verification") in ("visual_unstable", "visual_condition_unmet")) else None)
    elif task and view(task).get("desktop_steps"):
        steps = labels(view(task)["desktop_steps"])
        state, done, vision = task.status, 0, None
    else:
        return None, None
    if not steps:
        return None, None
    return dict(steps=steps, completed=done, status=state), vision
