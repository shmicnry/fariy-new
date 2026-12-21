"""Finite owner-approved desktop plans. Neither pixels nor model text can add steps."""
from time import monotonic, sleep

from fastapi import HTTPException

from . import desktop_control, desktop_vision
from .home_desktop import HomeDesktop, _LOCALIZED
from .service import fail

_CONDITIONS = {"播放按钮": "play", "暂停按钮": "pause", "数字键盘": "keypad"}


def labels(steps):
    result = []
    for index, step in enumerate(steps):
        name = step["application"]
        target = f"抖音（{name}）" if step["activity"] == "douyin" else _LOCALIZED.get(name, name)
        prefix = f"仅在看到{step['condition']}时" if step.get("condition") else ""
        condition = index + 1 < len(steps) and steps[index + 1].get("condition")
        samples = "最多 4 次，含条件复核" if condition else "2 至 3 次"
        result.append(prefix + {
            "open": f"打开{target}",
            "observe": f"核对{target}前台窗口",
            "click": f"点击计算器按钮「{step['control']}」",
            "point": f"短暂标出计算器按钮「{step['control']}」，不点击",
            "watch": f"连续观察{target}前台窗口（最多 6 次采样）",
            "prepare": f"核对{target}，需要时打开并复核",
            "visual": f"观察{target}窗口（本机采样{samples}）",
        }[step["action"]])
    return result


def execute(home, rid, steps, status, check, before_dispatch):
    if status.get("desktop_guard") is not True:
        fail(409, "desktop_guard_required")
    if any(step["action"] == "prepare" for step in steps) and status.get("desktop_prepare") is not True:
        fail(409, "desktop_guard_required")
    live = status.get("desktop_live") is True
    if not live and any(step["action"] in ("watch", "point") for step in steps):
        fail(409, "desktop_guard_required")
    if any(step["action"] in ("visual", "watch") for step in steps):
        if status.get("desktop_vision") is not True:
            fail(409, "desktop_vision_required")
        if status.get("screen_recording_permission") is not True:
            fail(403, "screen_recording_permission_required")

    def report(stage, completed, **extra):
        desktop_control.progress(home.db, rid, stage, completed, len(steps), **extra)

    proofs = []
    controls = ()
    fresh_until = None
    for index, step in enumerate(steps):
        if step.get("condition") and _CONDITIONS[step["condition"]] not in controls:
            fail(409, "visual_condition_unmet")
        controls = ()
        kind, app, action = step["activity"], step["application"], step["action"]
        def mark(op):
            nonlocal fresh_until
            before_dispatch()
            if step.get("condition") and live and (not fresh_until or monotonic() >= fresh_until):
                fail(409, "visual_condition_unmet")
            report("opening" if op == "open" else "acting", index, issued=True)
            fresh_until = None

        # Each observation sequence owns a fresh private window binding.
        desktop = HomeDesktop(home, require_idle=True, before_dispatch=before_dispatch, live=live,
                              before_issue=mark)

        def perform(op, **kwargs):
            check()
            return desktop.perform(kind, op, application=app, **kwargs)

        report({"visual": "scanning", "watch": "scanning", "point": "observing", "prepare": "observing", "open": "opening",
                "observe": "observing", "click": "acting"}[action], index)
        if (live and index and action in ("visual", "watch", "point")
                and steps[index - 1]["action"] == "open"
                and steps[index - 1]["application"] == app and app in ("Calculator", "Chess")):
            # The frontmost-app receipt precedes the end of the launch animation.
            # Allow AX and Quartz to settle before binding the first window.
            # A failed identity check still stops the plan without retrying.
            for _ in range(8):
                sleep(0.1)
                before_dispatch()
        if action in ("visual", "watch"):
            previous = baseline = None
            limit = 6 if action == "watch" else 3
            deadline = monotonic() + 15
            for sample in range(1, limit + 1):
                if action == "watch" and monotonic() >= deadline:
                    fail(409, "visual_unstable")
                state = perform("scan", visual=True)["visual_state"]
                check()
                stable = state == previous and bool(state["controls"] or state["regions"])
                summary = desktop_vision.summary(state, sample, stable)
                if action == "watch":
                    summary["watch"] = True
                report("scanning", index, vision=summary)
                if stable:
                    if action == "visual" or sample == limit or baseline and baseline != state:
                        controls = state["controls"]
                        break
                    baseline = state
                if sample == limit:
                    fail(409, "visual_unstable")
                previous = state
                # Stop a live watch early after takeover, cancellation or a
                # changed host. A short sampled view keeps the V17 contract.
                for _ in range(5 if live else 1):
                    sleep(0.1 if live else 0.5)
                    if live:
                        before_dispatch()
            # The owner condition permits an extra, pinned check. Never treat
            # yesterday's visible control or an earlier tab as permission.
            if live and index + 1 < len(steps) and (condition := steps[index + 1].get("condition")):
                if _CONDITIONS[condition] not in controls:
                    fail(409, "visual_condition_unmet")
                fresh = perform("scan", visual=True)["visual_state"]
                check()
                summary = desktop_vision.summary(fresh, sample + 1, fresh == state)
                summary["rechecked"] = True
                report("scanning", index, vision=summary)
                if fresh != state:
                    fail(409, "visual_condition_unmet")
                fresh_until = monotonic() + 2
            proof = "visual_verified"
        elif action == "prepare":
            # Only an observed absence may trigger the approved launch.
            try:
                proof = perform("observe", prepare_probe=True)["verification"]
            except HTTPException as exc:
                if exc.status_code != 409 or exc.detail not in ("target_not_frontmost", "application_not_running"):
                    raise
                perform("open")
                report("verifying", index, issued=True)
                perform("observe")
                proof = "opened_and_verified"
        else:
            proof = perform(action, **({"control": step["control"]} if action in ("click", "point") else {}))["verification"]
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
    elif task and (pair := view(task).get("practice", {}).get("pair")):
        from .desktop_workflow import labels as workflow_labels
        steps = workflow_labels(pair)
        state, done, vision = task.status, 0, None
    elif task and view(task).get("desktop_steps"):
        steps = labels(view(task)["desktop_steps"])
        state, done, vision = task.status, 0, None
    else:
        return None, None
    if not steps:
        return None, None
    return dict(steps=steps, completed=done, status=state), vision
