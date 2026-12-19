"""Isolated V32 scheduler exercise. Generated catalogs are not actual installed software."""

from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from fairy import lab_course, lab_runtime, lab_study, world

from tests import conftest, test_solo_lab
from tests.test_routine_apps import install

cleanup_postgres_schemas = conftest.cleanup_postgres_schemas
isolated_runtime = conftest.isolated_runtime
owner_app = conftest.owner_app
software = test_solo_lab.software
isolated = test_solo_lab.isolated


def test_cold_start_thirty_days(isolated, monkeypatch):
    obj, c, root, now, tick, report, apps, seen, state = isolated

    def frozen():
        return [
            sha256(Path(p.__file__).read_bytes()).hexdigest() for p in (lab_course, lab_runtime, lab_study)
        ]

    freeze = frozen()
    apps.clear()
    for kind in ("txt", "pdf", "png", "csv", "html", "rtf"):
        for _ in range(2):
            uid = uuid4().hex
            install(root, "Studio " + uid[:7], "org.test." + uid)
            apps["org.test." + uid] = dict(version="1", types=[kind])
    assert not report()["skills"]
    assert report()["ready"] == 12
    assert not c.get("/v2/home/tasks").json()["tasks"]
    base = now[0]
    outcomes = []
    sessions = []
    # Each scheduler invocation reads the previous database evidence. No task or goal is supplied.
    import copy

    for day in range(30):
        state["layout"] = "direct" if day < 8 else "select"
        for slot in range(5):
            now[0] = base + timedelta(days=day, minutes=11 * slot)
            worker = copy.copy(obj)
            before = len(seen)
            res = lab_study.tick(worker, world.clock())
            if res is None:
                break
            assert len(seen) == before + 1
            assert res["status"] == "completed", (day, slot, report()["recent"][0], seen[-1].actions)
            sessions.append(seen[-1].sample)
            result = report()
            outcomes.append(result["recent"][0])
            assert result["seconds"] <= 120 * 60
    assert len(sessions) == len(set(sessions))
    final = report()
    transfer = sum(r["phase"] == "transfer" for r in outcomes)
    repairs = sum(r["repaired"] for r in outcomes)
    assert len({s["application"] for s in final["skills"] if s["level"] == "verified"}) == 12
    assert transfer >= 3 and repairs >= 5
    assert frozen() == freeze and not c.get("/v2/home/tasks").json()["tasks"]
    print(
        dict(
            simulated_days=30,
            catalog=12,
            formats=6,
            rounds=len(outcomes),
            transfers=transfer,
            changed_routes=repairs,
            verified=final["verified"],
            frozen=freeze,
        )
    )
