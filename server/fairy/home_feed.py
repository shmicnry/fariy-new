"""Bounded Douyin browsing. Only a change in the observed public ID counts."""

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

    for index in range(limit):
        if index:
            # Check for intervention after the dwell, then bind the expected ID
            # in the same native process that will post exactly one key event.
            sleep(3.0 if autonomous else 1.0)
            if observe() != seen[-1]:
                break
            check()
            desktop.perform("douyin", "next", application=application, post_id=seen[-1])

        for attempt in range(3):
            if attempt:
                sleep(0.35)
            current = observe()
            if current and (not seen or current != seen[-1]):
                break
        if not index and request.post_id and current != request.post_id:
            fail(409, "document_mismatch")
        if not current or current in seen:
            break
        seen.append(current)

    confirmed = len(seen) == limit
    reason = "" if confirmed else "作品编号缺失、重复或页面已变化，已停止切换。"
    return {
        "verification": "feed_verified" if confirmed else "feed_unverified",
        "application": application,
        "post_ids": seen,
        "requested_count": limit,
        "summary": f"已核对 {len(seen)}/{limit} 个抖音作品页面。{reason}未核实观看时长或内容。",
    }
