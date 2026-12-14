"""Portable, private read-only projections of the growth journal. Never imported as code."""
import fcntl
import json

from . import growth, outlook
from .growth_api import capabilities
from .home_storage import FairyHome, _ensure_path, _write
from .mac_file_shares import walk


def _documents(db, state_dir):
    with db.sessions() as s:
        mode, revision = growth.settings(s)
        records = growth._tasks(s)
    docs = {name: [] for name in ("reflections", "failures", "proposals", "patches", "experiments",
                                  "tests", "releases", "lessons")}
    docs["capabilities"] = dict(mode=mode, revision=revision, tools=capabilities(db, state_dir))
    docs["outlook"] = outlook.overview(db)
    for row in records:
        task = growth._view(row, mode)
        data = json.loads(row.payload)
        report = data.get("report", {})
        ref = dict(id=row.id, revision=row.revision, title=task["title"])
        docs["reflections"].append(dict(ref, reason=task["reason"], occurrences=task["occurrences"]))
        docs["proposals"].append({k: v for k, v in task.items() if k not in ("actions", "diff")})
        for entry in data["history"]:
            section = {"active": "releases", "rolled_back": "releases", "failed": "failures"}.get(
                entry["status"], "experiments")
            docs[section].append(dict(ref, **entry))
            if entry["status"] in ("failed", "rolled_back", "active", "rejected"):
                docs["lessons"].append(dict(ref, at=entry["at"], outcome=entry["summary"]))
        if report:
            docs["tests"].append(dict(ref, passed=task["passed"], total=task["total"],
                                      summary=report["summary"], tests=report.get("tests")))
            if task["diff"]:
                docs["patches"].append(dict(ref, source_hash=report.get("source_hash"),
                                            digest=report.get("digest"), diff=task["diff"]))
    return docs


def sync(db, state_dir, *, outlook_only=False):
    home = FairyHome(state_dir)
    home.ensure()
    base = ("workspace", "evolution") if home.v12 else ("evolution",)
    with home._folder() as root:
        fcntl.flock(root, fcntl.LOCK_EX)
        docs = {"outlook": outlook.overview(db)} if outlook_only else _documents(db, state_dir)
        for name, values in docs.items():
            parts = (*base, name)
            _ensure_path(root, parts)
            with walk(root, parts) as directory:
                document = {"生成者": "Fairy 成长记录 · " + name, "记录": values}
                _write(directory, "current.json", json.dumps(document, indent=2, ensure_ascii=False) + "\n")
