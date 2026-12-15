"""Bounded Douyin browsing. Each transition needs two matching observations."""

from time import sleep

from fastapi import HTTPException

from .service import fail


def browse(desktop, request, check, *, autonomous, progress=None):
    limit = 2 if autonomous else request.count
    seen = []

    def report(stage):
        if progress is not None:
            progress(stage, len(seen), limit)

    report("opening")
    check()
    opened = desktop.perform(
        "douyin", "open", application=request.application, post_id=request.post_id
    )
    application = opened["application"]

    def observe(expected, *, advancing=False):
        stage = "verifying" if advancing else "observing"
        report(stage)
        # The initial page and a new destination can take time to render.
        # An already displayed page must still be present before a keypress.
        remaining = 3 if advancing or not seen else 1
        recoveries = 0
        candidate = ""
        while remaining:
            check()
            try:
                result = desktop.perform("douyin", "observe", application=application)
            except HTTPException as exc:
                if exc.status_code != 409 or exc.detail != "focus_mismatch":
                    raise
                # A different window may show the same application and post.
                if getattr(desktop, "bind_window", False) is not True or recoveries >= 2:
                    check()  # The owner may have taken over during the last probe.
                    raise
                # Retain the previous identity only as a veto. After a gap
                # both observations must be fresh, with no new input.
                expected = candidate or expected
                candidate = ""
                recoveries += 1
                remaining = 2
                report("recovering")
                sleep(0.35)
                continue
            if result["application"] != application:
                fail(409, "focus_mismatch")
            if result["verification"] != "foreground_observed":
                return ""
            current = result.get("post_id", "")
            if recoveries and not candidate:
                report(stage)
                if not expected:
                    return ""
            # Allow an empty page only during the initial load, before a gap.
            if expected and current != expected and (current or advancing or recoveries):
                return ""
            if candidate:
                return candidate if current == candidate else ""
            # The old page can still be visible while navigation settles.
            if current and (not advancing or current != seen[-1]):
                if not advancing and not recoveries:
                    return current
                if current in seen and advancing:
                    return ""
                candidate = current
            remaining -= 1
            if remaining:
                sleep(0.35)
        return ""

    def destination(previous):
        # The same-window sample can veto a transition, but cannot prove it.
        # Never put this transient ID in the activity or return it to a client.
        hints = []
        report("advancing")
        check()
        desktop.perform(
            "douyin", "next", application=application, post_id=previous,
            _transition_hint=hints.append,
        )
        expected = hints[0] if hints and hints[0] != previous else ""
        if expected in seen:
            return ""
        return observe(expected, advancing=True)

    current = observe(request.post_id or opened.get("post_id", ""))
    if request.post_id and current != request.post_id:
        fail(409, "document_mismatch")
    if current:
        seen.append(current)
    while seen and len(seen) < limit:
        report("waiting")
        for _ in range(6 if autonomous else 2):
            check()
            sleep(0.5)
        if observe(seen[-1]) != seen[-1]:
            break
        current = destination(seen[-1])
        if not current:
            break
        seen.append(current)

    check()
    report("verifying")
    confirmed = len(seen) == limit
    reason = "" if confirmed else "作品编号缺失、重复或未稳定，已停止切换。"
    return {
        "verification": "feed_verified" if confirmed else "feed_unverified",
        "application": application,
        "post_ids": seen,
        "requested_count": limit,
        "summary": f"已核对 {len(seen)}/{limit} 个抖音作品页面。{reason}未核实观看时长或内容。",
    }
