"""Offline exercise of the actual idle worker and solver with Chromium in place of the Mac AX transport.
Invoke with pytest -s scripts/verify_idle_growth.py and a disposable FAIRY_TEST_POSTGRES_URL.
"""

import os
from contextlib import contextmanager
from datetime import timedelta

from fairy import home, home_tasks, mac_bridge, practice_lab, world

from scripts.verify_software_browser import Browser
from tests import conftest, test_skill_growth
from tests.test_home import NOON, setup
from tests.test_home_requests import inbox
from tests.test_routine_apps import install, permit

cleanup_postgres_schemas = conftest.cleanup_postgres_schemas
isolated_runtime = conftest.isolated_runtime
owner_app = conftest.owner_app
software = test_skill_growth.software
idle = test_skill_growth.idle


class Documents:
    def __init__(self, pages):
        self.pages = pages
        self.active = 0
        self.action = None

    def observe(self):
        tabs = [
            {"role": "tab", "name": p.title(), "selected": i == self.active} for i, p in enumerate(self.pages)
        ]
        self.action = Browser(self.pages[self.active])
        frame = self.action.observe()
        frame["nodes"] = tabs + frame["nodes"]
        return frame

    def perform(self, window, verb, target, query):
        if target["role"] == "tab":
            (self.active,) = [i for i, p in enumerate(self.pages) if p.title() == target["name"]]
            self.pages[self.active].bring_to_front()
        else:
            self.action.perform(window, verb, target, query)


def test_empty_queue_to_browser_practice(owner_app, tmp_path, monkeypatch):
    from playwright.sync_api import sync_playwright

    app, c = owner_app
    service = app.state.home
    setup(
        c, activities=["desktop"], desktop_enabled=True, autonomous=True, auto_learn=True, interval_minutes=10
    )
    service.configure(0, {"mac_execute": True, "mac_installed_apps": True})
    permit(c).raise_for_status()
    inventory = tmp_path / "Applications"
    install(inventory, "Unknown Viewer", "org.sample.viewer")
    monkeypatch.setattr(mac_bridge, "APP_ROOTS", (inventory,))
    monkeypatch.setattr(practice_lab, "signature_ok", lambda app, **kw: True)
    monkeypatch.setattr(practice_lab, "profile", lambda app: "browser")
    monkeypatch.setattr(home, "desktop_idle", lambda: True)
    monkeypatch.setattr(home_tasks, "desktop_idle", lambda: True)
    stamps = [NOON]
    monkeypatch.setattr(world, "clock", lambda: stamps[0])
    seen = set()
    assert not c.get("/v2/home/tasks").json()["tasks"]
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, executable_path=os.getenv("FAIRY_TEST_CHROMIUM"))

        @contextmanager
        def temp(service, target, spec, check, epoch):
            check()
            folder = tmp_path / str(len(seen))
            folder.mkdir()
            assert spec["subject"] not in seen
            seen.add(spec["subject"])
            args, names = practice_lab.prepare(folder, "browser", spec["goal"], spec["subject"])
            context = browser.new_context(offline=True, service_workers="block")
            context.route("http://**", lambda route: route.abort())
            context.route("https://**", lambda route: route.abort())
            try:
                for url in args[-3:]:
                    context.new_page().goto(url)
                context.pages[0].bring_to_front()
                yield practice_lab.ScopedSurface(Documents(context.pages), names, spec)
            finally:
                context.close()

        monkeypatch.setattr(practice_lab, "workspace", temp)
        for i in range(10):
            stamps[0] = NOON + timedelta(days=i // 2, minutes=15 * (i % 2))
            task = service.tick(stamps[0])
            report = c.get("/v2/home/software").raise_for_status().json()
            print(i, task and task["status"], [(r["goal"], r["level"]) for r in report["skills"]], flush=True)
            assert task and task["status"] == "completed", report["study"]["recent"][0]
            assert all(t not in str(report) for t in seen)
            assert not inbox(c)["pending_count"]
            if report["study"]["verified"] == 4:
                break
        assert report["study"]["verified"] == 4 and not report["recommended"]
        browser.close()


def test_ten_days_with_synthetic_catalog(idle):
    """Check scheduling fairness at scale. Catalog and controls are synthetic."""
    _, client, root, cycle, _, history = idle
    for i in range(105):
        install(root, f"Test Studio {i:03}", f"org.sample.learn{i:03}")
    study = test_skill_growth.report(client)["study"]
    assert len(study["inventory"]) == 107 and study["ready"] == 106
    assert not client.get("/v2/home/tasks").raise_for_status().json()["tasks"]
    phases = []
    for day in range(10):
        for minutes in (1425 if day else 0, 15):
            assert cycle(minutes)["status"] == "completed"
        report = test_skill_growth.report(client)
        study = report["study"]
        assert study["used"] == 2 and not report["recommended"]
        pair = [r["phase"] for r in reversed(study["recent"][:2])]
        phases.extend(pair)
        print("day", day + 1, "verified", study["verified"], "phases", pair, flush=True)
    assert len(history) == len({ui.target for _, ui in history}) == 20
    assert study["verified"] >= 8 and {"review", "transfer"} <= set(phases)
    assert not inbox(client)["pending_count"]
