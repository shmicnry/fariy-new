"""Operator-only, no host UI. Exercise an enrolled offline guest using a throwaway test schema.
Use FAIRY_TEST_POSTGRES_URL for a disposable test instance. The explicit opt-in is required
even if an enrolled template is present. The only clock adjustment is between rounds.
"""

import os
from datetime import timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from fairy import lab_course, lab_runtime, lab_study, world

from tests import conftest
from tests.test_home import NOON, setup
from tests.test_routine_apps import permit

cleanup_postgres_schemas = conftest.cleanup_postgres_schemas
isolated_runtime = conftest.isolated_runtime
owner_app = conftest.owner_app


@pytest.mark.skipif(
    os.getenv("FAIRY_VERIFY_LAB") != "offline-clones", reason="requires explicit offline lab"
)
def test_guest(owner_app, monkeypatch):
    catalog = lab_runtime.inventory()
    assert catalog, "No intact, enrolled guest"
    app, client = owner_app
    service = app.state.home
    setup(
        client,
        activities=["desktop"],
        desktop_enabled=True,
        auto_learn=True,
        autonomous=True,
        daily_limit=1,
    )
    service.configure(0, {"mac_execute": True, "mac_installed_apps": True})
    permit(client).raise_for_status()
    clock = [NOON]
    monkeypatch.setattr(world, "clock", lambda: clock[0])

    def report():
        return client.get("/v2/home/software").raise_for_status().json()["study"]["lab"]

    def fingerprint():
        return [
            sha256(Path(m.__file__).read_bytes()).hexdigest() for m in (lab_study, lab_runtime, lab_course)
        ]

    before = fingerprint()
    rounds = int(os.environ.get("FAIRY_VERIFY_ROUNDS", "2"))
    assert 2 <= rounds <= 30
    initial = report()
    print("Declared guest apps", len(catalog), "matched", initial["ready"], flush=True)
    assert initial["ready"] and not initial["skills"]
    completed = 0
    for i in range(rounds):
        clock[0] = NOON + timedelta(minutes=11 * i)
        assert not client.get("/v2/home/tasks").raise_for_status().json()["tasks"]
        # Only the lab lane. Never run a host application, even if the guest is unavailable.
        outcome = lab_study.tick(service, world.clock())
        if not outcome:
            print(report()["reason"], flush=True)
            break
        status = report()
        row = status["recent"][0]
        print(i, row["application"], row["goal"], row["phase"], row["detail"], flush=True)
        assert lab_runtime.inventory() == catalog and before == fingerprint()
        if outcome["status"] == "completed":
            completed += 1
        if outcome["status"] == "blocked" and not status["plans"]:
            break
    final = report()
    print("Successful rounds", completed, "skills", final["verified"], "hashes", before)
    assert final["verified"] >= 1, "No independently repeated guest skill"
