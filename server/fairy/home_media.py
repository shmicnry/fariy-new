"""Life-shelf choices, local reading bookmarks, and evidence from a named Mac player."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import unquote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text

from . import desktop_control, home_library, home_methods
from .home import PlaybackFocusError, PlaybackStage, check_enabled
from .home_desktop import HomeDesktop, desktop_idle
from .home_policy import resources
from .home_spaces import policy
from .service import fail
from .store import Record, view

_READING_SIZE = 1200
_NATIVE = {".mp3", ".m4a", ".wav", ".aac", ".aiff", ".mov", ".mp4", ".m4v"}
_PLAYERS = {
    "music": ("QuickTime Player", "Music", "VLC"),
    "video": ("QuickTime Player", "TV", "VLC"),
}
_CLOCK = re.compile(r"(?:(\d{1,3}):)?(\d{1,2}):([0-5]\d)(?:[.,](\d{1,3}))?")
_STATES = {"play": "paused", "播放": "paused", "pause": "playing", "暂停": "playing"}
_QUICKTIME = "com.apple.QuickTimePlayerX"


def _preferences():
    return select(Record).where(
        Record.scope == "owner", Record.kind == "home_media_preference", Record.status == "active"
    )


def _library_state(s, keys):
    """A newer, explicit import may have restored a previously revoked item."""
    rows = s.execute(
        text("""
        SELECT DISTINCT ON (payload::jsonb->>'source_key') payload::jsonb->>'source_key', status
        FROM records WHERE scope='owner' AND kind='home_knowledge'
          AND COALESCE(payload::jsonb->>'space', 'life')='life'
          AND payload::jsonb->>'source_key'=ANY(CAST(:keys AS text[]))
        ORDER BY payload::jsonb->>'source_key', (payload::jsonb->>'version')::integer DESC,
                 created_at DESC, id DESC
    """),
        {"keys": list(keys)},
    )
    excluded = {key for key, status in rows if status != "active"}
    ratings = s.scalars(
        _preferences().where(
            text("payload::jsonb->>'source'=ANY(CAST(:keys AS text[]))").bindparams(keys=list(keys))
        )
    )
    return excluded, {item["source"]: item["score"] for item in map(view, ratings)}


def _choose(home, request, history, skip=()):
    kind = request.activity
    sources = {key: item for key, item in home._sources().items() if item["kind"] == kind}
    with home.db.sessions() as s:
        excluded, scores = _library_state(s, sources)
    if request.source:
        if request.source in excluded:
            fail(409, "source_revoked")
        if request.source not in sources:
            fail(404, "home_source_unavailable")
        return request.source, sources[request.source]
    recent = [
        item
        for item in history
        if item["activity"] == kind
        and item["status"] == "completed"
        and item.get("action") in ("start", "open")
    ]
    keys = [item.get("source") for item in recent]
    eligible = [key for key in sources if key not in skip and key not in excluded and scores.get(key) != -1]
    if not eligible:
        fail(409, "source_revoked" if excluded else "home_source_unavailable")
    if kind == "read" and request.action == "start":
        from . import resource_plan
        readable = [key for key in eligible if resource_plan.readable(sources[key])]
        eligible = readable or eligible
        bookmark = next(
            (item for item in recent if item.get("media", {}).get("state") == "reading"), None
        )
        if (
            bookmark
            and bookmark["source"] in eligible
            and bookmark["media"]["end"] < bookmark["media"]["total"]
        ):
            return bookmark["source"], sources[bookmark["source"]]
    # Favorites receive priority, with a one-turn rest before repeating the last item.
    key = max(
        eligible,
        key=lambda k: (
            scores.get(k, 0) - 2 * int(keys[:1] == [k]),
            keys.index(k) if k in keys else len(keys),
        ),
    )
    return key, sources[key]


def _read(home, source, key):
    with home.db.sessions() as s:
        space = policy(s, "life")
        if "import" not in space["tools"]:
            fail(403, "space_tool_disabled")
        initial = home_library.source_revision(s, "life", key)
        if initial and initial.status == "revoked":
            fail(409, "source_revoked")
        previous = s.scalar(
            select(Record)
            .where(
                Record.scope == "owner",
                Record.kind == "home_activity",
                Record.status == "completed",
                text(
                    "payload::jsonb->>'source' = :key AND payload::jsonb->'media'->>'state' = 'reading'"
                ).bindparams(key=key),
            )
            .order_by(Record.created_at.desc(), Record.id.desc())
            .limit(1)
        )
        last = view(previous)["media"] if previous else {}
    result = home_library.extract_source(home.storage, source)
    if (
        hashlib.sha256(home.storage.read_source(source["path"])).hexdigest()
        != result["file_sha256"]
    ):
        fail(409, "home_source_unavailable")
    details = _passage(result["text"], space, key, source["title"], last)
    return dict(details, _book=(source, result, initial, space["revision"]))


def _passage(content, space, key, title, last):
    fingerprint = hashlib.sha256(content.encode()).hexdigest()
    start = last["end"] if last.get("version") == fingerprint and last["end"] < len(content) else 0
    end = min(len(content), start + _READING_SIZE)
    if end < len(content):
        boundary = max(content.rfind(c, start + _READING_SIZE // 2, end) for c in "。！？\n")
        if boundary != -1:
            end = boundary + 1
    # Persist only the offsets into the active version. An owner can withdraw the source.
    sentence = home_methods.digest(content[start:end], space["goal"])
    offset = content.find(sentence, start, end)
    return {
        "source": key,
        "verification": "text_extracted",
        "media": {
            "state": "reading",
            "version": fingerprint,
            "start": start,
            "end": end,
            "total": len(content),
            "offset": offset,
            "length": len(sentence),
        },
        "summary": f"读到《{title}》第 {start + 1} 至 {end} 字，共 {len(content)} 字。"
        + ("已读到末尾。" if end == len(content) else "下次从这里接着读。"),
    }


def _seconds(value):
    # QuickTime and VLC can expose the elapsed and total times in a single label.
    elapsed = re.split(r"\s*/\s*|\s+[-–]\s+|\s+of\s+", value.strip(), 1)[0]
    match = _CLOCK.fullmatch(elapsed)
    if not match or (match[1] and int(match[2]) >= 60):
        return None
    return (
        int(match[1] or 0) * 3600
        + int(match[2]) * 60
        + int(match[3])
        + float("0." + (match[4] or "0"))
    )


def _matches_file(window, path, title_unique):
    if any(window.get(field, True) is not True for field in ("main", "focused")):
        return False
    if "document" in window:
        # Newer QuickTime helpers can attest to the actual path. Never follow a
        # URL or open any path reported by the accessibility tree.
        document = window["document"]
        if not isinstance(document, str) or not document:
            return False
        if not document.startswith("/"):
            try:
                url = urlsplit(document)
                if (
                    url.scheme != "file"
                    or url.netloc not in ("", "localhost")
                    or url.query
                    or url.fragment
                ):
                    return False
                document = unquote(url.path, errors="strict")
            except ValueError:
                return False
        return unicodedata.normalize("NFC", document) == unicodedata.normalize(
            "NFC", str(path.resolve())
        )
    # The 0.2.4 bridge returns only a window title.
    title = window.get("title")
    return (
        title_unique
        and isinstance(title, str)
        and unicodedata.normalize("NFC", title)
        in {unicodedata.normalize("NFC", path.name), unicodedata.normalize("NFC", path.stem)}
    )


def _snapshot(tree, bundle, path, title_unique):
    """Reduce one AX response to a process, unambiguous transport state and elapsed time."""
    pid, nodes = tree.get("pid"), tree.get("nodes")
    if (
        tree.get("bundle_id") != bundle
        or type(pid) is not int
        or pid <= 0
        or not isinstance(nodes, list)
        or len(nodes) > 250
        or not all(isinstance(n, dict) for n in nodes)
    ):
        return None
    windows = [n for n in nodes if n.get("role") == "AXWindow"]
    if len(windows) != 1 or any(n.get("role") in ("AXSheet", "AXDialog") for n in nodes):
        return None
    if not _matches_file(windows[0], path, title_unique):
        return None
    controls, times, sliders = set(), set(), set()
    elapsed, durations = [], []
    for node in nodes:
        role = node.get("role")
        label = str(node.get("description", "")).strip().casefold()
        if (
            bundle == _QUICKTIME
            and role == "AXCheckBox"
            and node.get("enabled") is True
            and label in ("播放/暂停", "play/pause")
        ):
            # QuickTime exposes a toggle, not a command stating the current state.
            if "toggle" in controls:
                return None
            controls.add("toggle")
        if role == "AXButton" and node.get("enabled") is True:
            for name in ("description", "title"):
                state = _STATES.get(str(node.get(name, "")).strip().casefold())
                if state:
                    controls.add(state)
        if role not in ("AXStaticText", "AXSlider", "AXValueIndicator"):
            continue
        value = node.get("value_description") or node.get("value")
        if isinstance(value, str) and (timestamp := _seconds(value)) is not None:
            if role == "AXStaticText" and label in ("经过时间", "elapsed time"):
                elapsed.append(timestamp)
            if role == "AXStaticText" and label in ("时间长度", "duration"):
                durations.append(timestamp)
            (times if role == "AXStaticText" else sliders).add(timestamp)
    if len(controls) != 1:
        return None
    if "toggle" in controls:
        if len(elapsed) != 1 or len(durations) != 1 or not 0 <= elapsed[0] < durations[0]:
            return None
        return pid, "toggle", elapsed[0], durations[0]
    # Some players show elapsed and total in separate labels. Accept the
    # smaller value only if the total stays identical across observations.
    clocks = sorted(sliders or times)
    if len(clocks) > 2:
        return None
    return (
        pid,
        controls.pop(),
        clocks[0] if clocks else None,
        clocks[1] if len(clocks) == 2 else None,
    )


def _players(desktop):
    config = desktop.bridge._config()
    selected = {"music": [], "video": []}
    if config.get("mac_execute"):
        from .mac_bridge import application_grants
        grants = application_grants(config)
        for kind, players in _PLAYERS.items():
            for name in players:
                try:
                    desktop._target(kind, name, "", grants)
                except HTTPException as exc:
                    if exc.detail != "application_outside_allowlist":
                        raise
                else:
                    selected[kind].append(name)
    return selected


def _play(desktop, request, key, source, live, title_unique, native_play, progress=None):
    kind = request.activity
    path = Path(source["path"])
    app = request.application
    if not app and path.suffix.lower() in _NATIVE and "QuickTime Player" in _players(desktop)[kind]:
        app = "QuickTime Player"
    live(before_input=True)
    opened = desktop.perform(kind, "open", path=str(path), application=app)
    app, bundle = opened["application"], opened["bundle_id"]
    receipt = {"source": key, "application": app}
    if request.action == "open":
        return dict(
            receipt,
            verification="foreground_verified",
            media={"state": "opened"},
            summary=f"{app} 已切到前台，未核实播放或阅读进度。",
        )

    def perform(action, stage, **kwargs):
        try:
            desktop.perform(kind, action, application=app, **kwargs)
        except HTTPException as exc:
            if bundle == _QUICKTIME and exc.status_code == 409 and exc.detail == "unsafe_focus":
                raise PlaybackFocusError(exc, stage) from exc
            raise

    def observe(stage):
        if progress is not None:
            progress("verifying" if stage == PlaybackStage.POST_PLAY_OBSERVE else "observing")
        live()
        perform("observe", stage)
        revision = live()
        tree = (desktop.bridge.ax_tree(bundle) if revision is None
                else desktop.bridge.ax_tree(bundle, desktop_revision=revision))
        live()
        return _snapshot(tree, bundle, path, title_unique)

    input_receipt = "none"

    def unverified(reason):
        return dict(
            receipt,
            verification="playback_unverified",
            media={"state": "unverified", "reason": reason, "input_receipt": input_receipt},
            summary=f"{app} 已切到前台，未核实所选文件的播放进度。",
        )

    try:
        if bundle == _QUICKTIME:
            # Launch Services can activate QuickTime before its document is focused.
            sleep(0.8)
        before = observe(PlaybackStage.INITIAL_OBSERVE)
        if not before:
            return unverified("snapshot_unavailable")
        state = before[1]
        # Never toggle a player which may already have started automatically.
        if state == "toggle":
            began = monotonic()
            sleep(1.3)
            after = observe(PlaybackStage.PRE_PLAY_OBSERVE)
            if after != before:
                # A moving clock proves autoplay. Never pause it or correct a jump.
                return _progress(receipt, before, after, monotonic() - began, unverified)
        if state == "paused":
            sleep(0.3)
            after = observe(PlaybackStage.PRE_PLAY_OBSERVE)
            if after != before:
                return unverified("evidence_changed" if after else "snapshot_unavailable")
        if state in ("paused", "toggle"):
            if progress is not None:
                progress("acting")
            live(before_input=True)
            if bundle == _QUICKTIME and native_play:
                perform("play_file", PlaybackStage.PLAY_FILE, path=str(path), expected_pid=before[0])
                input_receipt = "button_pressed"
            elif state == "toggle":
                return unverified("control_unavailable")
            else:
                desktop.perform(kind, "play_pause", application=app)
                input_receipt = "input_posted_effect_unverified"
        began = monotonic()
        sleep(1.2)
        after = observe(PlaybackStage.POST_PLAY_OBSERVE)
        elapsed = monotonic() - began
    except HTTPException as exc:
        if exc.detail == "player_path_control_unavailable":
            return unverified("control_unavailable")
        if exc.detail in ("mac_ax_tree_failed", "mac_ax_tree_invalid_output"):
            return unverified("snapshot_unavailable")
        raise
    return _progress(receipt, before, after, elapsed, unverified)


def _progress(receipt, before, after, elapsed, unverified):
    pid, state, start, duration = before
    expected = "toggle" if state == "toggle" else "playing"
    if not after:
        return unverified("snapshot_unavailable")
    if after[:2] != (pid, expected) or duration != after[3]:
        return unverified("evidence_changed")
    if start is None or after[2] is None:
        return unverified("clock_missing")
    end = after[2]
    if end == start:
        return unverified("clock_stalled")
    if not 0.1 <= end - start <= max(1.5, elapsed * 1.5 + 1):
        return unverified("clock_jump")
    app = receipt["application"]
    return dict(
        receipt,
        verification="playback_progress_verified",
        media={"state": "progress", "start": start, "end": end},
        summary=f"已核实 {app} 的播放进度从 {start:g} 秒前进到 {end:g} 秒。",
    )


def _idle_read(home, request, rid, prefs, history, key, source):
    from . import resource_plan
    from .home import _change
    from .home_requests import blockers
    from .home_study import has_direction

    skipped = set()
    while True:
        home._live(rid, prefs.revision)
        with home.db.sessions() as s:
            if "read" in blockers(s) or has_direction(s):
                fail(409, "home_stopped")
            plan = view(home.get(s, rid, "home_activity"))["resource_plan"]
        try:
            result = _read(home, source, key)
        except HTTPException as error:
            if error.detail not in resource_plan.RETRY:
                raise
            plan["attempts"].append(dict(method=resource_plan.method(source), result=error.detail))
            with home.db.tx() as s:
                row = home.get(s, rid, "home_activity")
                if row.status != "running" or not resource_plan.current(s, check_enabled(s), plan):
                    fail(409, "home_stopped")
                _change(row, "running", resource_plan=plan)
            skipped.add(key)
            if len(skipped) >= resource_plan.LIMIT:
                raise
            try:
                key, source = _choose(home, request, history, skipped)
            except HTTPException as no_more:
                if no_more.detail in ("source_revoked", "home_source_unavailable"):
                    raise error
                raise
            continue
        plan["attempts"].append(dict(method=resource_plan.method(source), result=result["verification"]))
        return dict(result, resource_plan=plan)


def perform_media(home, request, rid, prefs, history, autonomous, guard=None):
    """Called after HomeService has reserved an activity and checked the resource budget."""
    if request.activity not in ("read", "music", "video") or request.action not in (
        "start",
        "open",
    ):
        fail(422, "mac_home_action_denied")
    if request.activity not in prefs.activities or (
        request.requires_desktop() and not prefs.desktop_enabled
    ):
        fail(403, "home_activity_denied")
    key, source = _choose(home, request, history)
    if not request.requires_desktop():
        if autonomous and not request.source and guard is None:
            return _idle_read(home, request, rid, prefs, history, key, source)
        home._live(rid, prefs.revision)
        return _read(home, source, key)
    if not resources(home.storage.root)["gui"]:
        fail(409, "gui_unavailable")
    background = autonomous or guard is not None
    desktop = HomeDesktop(home, before_dispatch=lambda: home._live(rid, prefs.revision, guard))
    status = {}
    if background or request.action == "start":
        status = desktop.bridge.status()
        desktop.require_idle = background and status.get("desktop_guard") is True
        if not status["home_actions"]:
            fail(409, "mac_bridge_helper_unavailable")
        if not status["execute_action_available"]:
            fail(409, "mac_execute_not_enabled")
        if status["accessibility_permission"] is not True:
            fail(409, "accessibility_permission_required")
    path = Path(source["path"])
    title_unique = (
        sum(
            unicodedata.normalize("NFC", Path(item["path"]).stem).casefold()
            == unicodedata.normalize("NFC", path.stem).casefold()
            for item in home._sources().values()
        )
        == 1
    )

    def identity():
        try:
            info = path.lstat()
        except OSError:
            fail(409, "home_source_unavailable")
        if info.st_nlink != 1:
            fail(409, "home_source_unavailable")
        return info.st_dev, info.st_ino, info.st_mtime_ns, info.st_size

    initial = identity()
    if autonomous and not request.source and not request.application and guard is None:
        # Select before opening anything. Never try a second player after an uncertain input.
        installed = desktop.bridge.applications()["applications"]
        names = {item["name"] for item in installed}
        players = [name for name in _players(desktop)[request.activity] if name in names]
        if players:
            from .home_desktop import _target_names
            order = list(_target_names(request.activity, path))
            if path.suffix.lower() in _NATIVE:
                order.insert(0, "QuickTime Player")
            selected = next(name for name in order if name in players)
            request = request.model_copy(update={"application":selected})

    def live(*, before_input=False):
        if before_input:
            with home.db.sessions() as s:
                excluded, ratings = _library_state(s, [key])
                if excluded:
                    fail(409, "source_revoked")
                if not request.source and ratings.get(key) == -1:
                    fail(409, "home_stopped")
        revision = home._live(rid, prefs.revision, guard)
        if background and not desktop_idle():
            fail(409, "desktop_interrupted")
        if initial != identity():
            fail(409, "home_source_unavailable")
        return revision

    def progress(stage):
        desktop_control.progress(home.db, rid, stage)

    progress("opening")
    result = _play(desktop, request, key, source, live, title_unique, status.get("quicktime_control"), progress)
    if autonomous and request.application and guard is None:
        with home.db.sessions() as s:
            plan = view(home.get(s, rid, "home_activity")).get("resource_plan")
        if plan:
            plan["attempts"].append(dict(method=request.application, result=result["verification"]))
            result["resource_plan"] = plan
    return result


class Rating(BaseModel):
    model_config = ConfigDict(extra="forbid")
    score: int = Field(strict=True, ge=-1, le=1)


def _review(s, row, can_quote):
    activity = view(row)
    media = activity["media"]
    item = {
        "source": activity["source"],
        "state": media["state"],
        "summary": activity["summary"],
        "at": row.created_at,
    }
    if (
        activity.get("verification") == "playback_unverified"
        and media["state"] == "unverified"
        and media.get("reason") in (
            "snapshot_unavailable", "evidence_changed", "clock_missing",
            "clock_stalled", "clock_jump", "control_unavailable",
        )
        and media.get("input_receipt") in ("none", "button_pressed", "input_posted_effect_unverified")
    ):
        item.update(reason=media["reason"], input_receipt=media["input_receipt"])
    if can_quote and media["state"] == "reading" and activity.get("source_ids"):
        source = home_library.require_source(s, activity["source_ids"][0], "life")
        data = view(source)
        if data["sha256"] == media["version"] and data["source_key"] == item["source"]:
            offset = media["offset"]
            item["quote"] = data["text"][offset : offset + media["length"]]
            label = next(
                (
                    piece["label"]
                    for piece in data.get("locations", [])
                    if piece["start"] <= offset < piece["end"]
                ),
                "text",
            )
            item["location"] = f"{'正文' if label == 'text' else label} · 字符 {offset + 1}"
    return item


def media_routes(home, owner):
    def private(response: Response):
        response.headers["Cache-Control"] = "private, no-store"

    router = APIRouter(prefix="/home/media", dependencies=[Depends(owner), Depends(private)])

    @router.get("")
    def listing():
        with home.db.sessions() as s:
            check_enabled(s)
        sources = home._sources()
        players = _players(HomeDesktop(home))
        with home.db.tx() as s:
            prefs = check_enabled(s)
            excluded, scores = _library_state(s, sources)
            items = [
                {"id": key, "kind": src["kind"], "title": src["title"], "score": scores.get(key, 0)}
                for key, src in sources.items()
                if key not in excluded and src["kind"] in prefs.activities
            ]
            query = (
                select(Record)
                .where(
                    Record.scope == "owner",
                    Record.kind == "home_activity",
                    Record.status == "completed",
                    text("payload::jsonb->'media' IS NOT NULL"),
                )
                .order_by(Record.created_at.desc())
                .limit(10)
            )
            visible = {item["id"] for item in items}
            can_quote = "search" in policy(s, "life")["tools"]
            recent = [
                _review(s, row, can_quote)
                for row in s.scalars(query)
                if view(row)["source"] in visible
            ]
            return {"items": items, "recent": recent, "players": players}

    @router.put("/{source}/preference")
    def rate(source: str, body: Rating):
        with home.db.tx() as s:
            prefs = check_enabled(s)
            item = home.source(source)
            if item["kind"] not in prefs.activities:
                fail(403, "home_activity_denied")
            excluded, _ = _library_state(s, [source])
            if excluded:
                fail(409, "source_revoked")
            row = s.scalar(
                _preferences().where(
                    text("payload::jsonb->>'source' = :key").bindparams(key=source)
                )
            )
            values = {"source": source, "score": body.score}
            if row:
                if not body.score:
                    s.delete(row)
                else:
                    row.payload = json.dumps(values)
                    row.revision += 1
            elif body.score:
                home.db.add(s, "owner", "home_media_preference", values)
            return values

    return router
