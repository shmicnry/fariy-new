"""One disposable observation plan per explicit owner search. No site routines."""
import asyncio
from dataclasses import dataclass, field
from typing import NamedTuple
from urllib.parse import urlsplit

from . import decision, embodiment, method_memory, page_evidence, web_search
from .link_fetch import validate_url
from .store import Record


# Keep a margin inside the 30-second plan for cancellation, browser cleanup
# and final grant checks, even if a second source never finishes.
_READ_SECONDS = 27
_SECONDARY_SECONDS = 12


class Strategy(NamedTuple):
    key: str
    label: str
    version: str = "1"


class Corrections:
    family = "public_filters"
    methods = (Strategy("calendar", "选择可见日期"), Strategy("parameter", "校正链接日期"))


@dataclass
class Visit:
    service: object
    turn: dict
    trial: object = None
    catalogue: tuple | None = None
    zone: str | None = None
    presentation: dict | None = None
    comparisons: list[str] = field(default_factory=list)
    rendered: bool = False
    corrected: bool = False
    learned: bool = False
    list_only: bool = False
    gaps: set[str] = field(default_factory=set)
    blocked: bool = False
    unavailable: bool = False
    redirected: bool = False
    observed: bool = False
    visible: bool = False
    attempted: bool = False
    gate: str | None = None
    site: str | None = None

    def clock(self):
        from datetime import datetime
        from .chat_reminders import local_zone
        zone = local_zone(self.zone)
        return datetime.now(zone) if zone else None

    def current(self, s):
        row = s.get(Record, self.turn["id"])
        if (row and row.status == "pending" and row.revision == self.turn["revision"]
                and self.service.turn_source_visible(s, row)):
            return embodiment.require_active(s)

    async def read(self, urls, terms=None, day=None):
        from .read_tools import Trial
        from . import browser_session, web_skills

        endpoint = web_search.search_url()
        if not endpoint or not urls:
            return {}
        with self.service.db.sessions() as s:
            epoch = self.current(s)
            if epoch is None:
                return {}
            ranks = method_memory.ranking(s, epoch, Corrections)
        self.trial = Trial(epoch, Corrections.family, [], self.turn["revision"])
        grant = browser_session.authorization(self.service)
        self.visible = grant is not None
        # A known stale page need not be opened first in the foreground.
        baseline = list(Corrections.methods)
        if self.visible:
            baseline.reverse()
        waiting = []
        methods = [m for m in baseline if m.key not in ranks or not ranks[m.key].paused]
        methods.sort(key=lambda m: ranks[m.key].score if m.key in ranks else 0, reverse=True)
        outcomes = {}
        self.rendered = True

        async def one(url):
            try:
                validate_url(url)
            except ValueError:
                return
            target = page_evidence.destination(url, day)
            if not target:
                return
            change = target != url
            if change and not methods:
                return
            request = dict(
                url=url, corrected=target if change else None, article=terms is None,
                day=day and day.isoformat(), methods=[m.key for m in methods])
            if self.visible:
                self.attempted = True
                if terms and not change:
                    with self.service.db.sessions() as s:
                        skills = web_skills.skills(s,epoch,urlsplit(url).netloc)
                    request["lesson"] = web_skills.goal(terms, day, skills, not self.list_only)
                result, window = await browser_session.open_page(grant, active, **request)
                if window:
                    waiting.append((window, result["gate"]))
            else:
                result = await web_search.rendered_page(**request)
            if not result:
                self.unavailable = True
                return
            gap = result.get("diagnosis")
            if isinstance(gap, str) and gap in ("scope_changed","conflict","no_stable_region","ambiguous_region","unconfirmed"):
                self.gaps.add(gap)
            if result.get("redirected"):
                self.redirected = True
                return
            if result.get("blocked"):
                self.blocked = True
                return
            if "lesson" in request and (catalogue := result.get("catalogue")) and active():
                checked = web_skills.evaluate(catalogue, url, request["lesson"])
                if checked:
                    self.observed = True
                    body, self.presentation, complete = self.catalogue = checked
                    web_skills.remember(self, epoch, catalogue, skills, complete, task=request["lesson"])
                    return self.presentation["destinations"]["source"], body
                self.gaps.add("scope")
            if self.list_only:
                return
            for frame in result.get("attempts", []):
                key = frame["key"]
                if key not in ([m.key for m in methods] if change else ["observe"]):
                    continue
                self.observed = True
                self.corrected |= change
                self.learned |= change and methods != baseline
                if terms is None:
                    if frame["url"] == url and frame.get("stable") and frame["body"].strip():
                        return url, frame["body"][:1200]
                    continue
                quotes = page_evidence.extract(frame, terms, day, now=self.clock()) if frame["url"] == target else []
                if change:
                    outcomes[key] = outcomes.get(key, False) or bool(quotes)
                if quotes:
                    return target, "、".join(quotes)
                # An empty result can still establish the filters, never a fare.
                if (day and frame["url"] == target and day.isoformat() in target
                        and page_evidence.selected_scope(frame, terms, day)
                        and target not in self.comparisons):
                    self.comparisons.append(target)

        def active():
            with self.service.db.sessions() as s:
                ok = self.current(s) == epoch and web_search.search_url() == endpoint
            return ok and (not self.visible or browser_session.authorization(self.service) == grant)

        async def batch(_):
            partial = None
            pairs = list(urls.items())[:3]
            width = 1 if self.visible else 2
            deadline = asyncio.get_running_loop().time() + _READ_SECONDS
            for start in range(0, len(pairs), width):
                group = pairs[start:start + width]
                if not group or not active():
                    break
                if self.visible and self.list_only:
                    # One foreground reader at a time. A late source must not
                    # consume the only copy of an earlier checked catalogue.
                    left = deadline - asyncio.get_running_loop().time()
                    if left <= 0:
                        break
                    try:
                        async with asyncio.timeout(min(left, _SECONDARY_SECONDS) if partial else left):
                            results = [await one(group[0][1])]
                    except OSError:
                        self.unavailable = True
                        continue
                    if not active():
                        raise decision.Invalidated()
                    if start and results[0] and self.catalogue:
                        self.corrected = True
                else:
                    results = await asyncio.gather(*(one(u) for _, u in group))
                found = {i: result for (i, _), result in zip(group, results) if result}
                if not found:
                    continue
                if not self.catalogue or self.catalogue[2]:
                    return found
                # Only keep feedback belonging to the result actually shown.
                quality = (bool(self.trial.events), len(self.presentation["destinations"]["items"]))
                if not partial or quality > partial[0]:
                    partial = quality, found, self.catalogue, self.presentation, self.trial, self.learned, self.corrected
                self.catalogue = self.presentation = None
                self.learned = self.corrected = False
                self.trial = Trial(epoch, Corrections.family, [], self.turn["revision"])
            if partial and active():
                _, found, self.catalogue, self.presentation, self.trial, self.learned, self.corrected = partial
                return found
            return {}

        plan = decision.Plan([decision.Method("render", "pages", (), batch, timeout=30)],
                             seconds=31, guard=active)
        try:
            results = await plan.solve("pages")
            if results == {} and waiting and active():
                window, gate = waiting[0]
                if browser_session.retain(self.service, self.turn["id"], window):
                    self.gate = gate
                    self.site = urlsplit(window.url).hostname
                    waiting.pop(0)
        except decision.Invalidated:
            self.catalogue = self.presentation = None
            self.trial.events.clear()
            self.corrected = self.learned = False
            return {}
        finally:
            for window, _ in waiting:
                await asyncio.to_thread(window.close)
        if results is None:
            self.unavailable = True
        elif self.catalogue is None:
            self.trial.events.extend((m, outcomes[m.key], ranks.get(m.key)) for m in methods if m.key in outcomes)
        return results or {}
