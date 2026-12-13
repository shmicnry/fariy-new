"""Bounded Douyin browsing. Each transition needs two matching observations."""

from time import sleep

from .service import fail


def browse(desktop, request, check, *, autonomous):
    limit = 2 if autonomous else request.count
    check()
    opened = desktop.perform(
        "douyin", "open", application=request.application, post_id=request.post_id
    )
    application = opened["application"]
    seen = []

    def observe():
        check()
        result = desktop.perform("douyin", "observe", application=application)
        if result["application"] != application:
            fail(409, "focus_mismatch")
        if result["verification"] != "foreground_observed":
            return ""
        return result.get("post_id", "")

    def samples():
        for attempt in range(3):
            if attempt:
                sleep(0.35)
            yield observe()

    def destination(previous):
        # The same-window sample can veto a transition, but cannot prove it.
        # Never put this transient ID in the activity or return it to a client.
        hints = []
        check()
        desktop.perform(
            "douyin", "next", application=application, post_id=previous,
            _transition_hint=hints.append,
        )
        expected = hints[0] if hints and hints[0] != previous else ""
        if expected in seen:
            return ""
        candidate = ""
        for current in samples():
            if expected and current != expected:
                return ""
            if candidate:
                return candidate if current == candidate else ""
            # The old page can still be visible while navigation settles.
            if current and current != previous:
                if current in seen:
                    return ""
                candidate = current
        return ""

    current = next((value for value in samples() if value), "")
    if request.post_id and current != request.post_id:
        fail(409, "document_mismatch")
    if current:
        seen.append(current)
    while seen and len(seen) < limit:
        # Check for intervention after the dwell, then bind the expected ID
        # in the same native process that will post exactly one key event.
        sleep(3.0 if autonomous else 1.0)
        if observe() != seen[-1]:
            break
        current = destination(seen[-1])
        if not current:
            break
        seen.append(current)

    confirmed = len(seen) == limit
    reason = "" if confirmed else "作品编号缺失、重复或未稳定，已停止切换。"
    return {
        "verification": "feed_verified" if confirmed else "feed_unverified",
        "application": application,
        "post_ids": seen,
        "requested_count": limit,
        "summary": f"已核对 {len(seen)}/{limit} 个抖音作品页面。{reason}未核实观看时长或内容。",
    }
