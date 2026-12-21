"""Run against new, disposable AppKit fixtures only. No changes to installed apps."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import uuid

from fastapi import HTTPException

from fairy import software_engine as engine
from fairy.software_skills import Native
from fairy.bridge_process import run_bridge

root = Path.cwd()
bridge = Path(os.environ["FAIRY_MAC_BRIDGE_EXECUTABLE"])
assert root.name.startswith("fairy40.") and bridge.parents[3] == root


def idle():
    return json.loads(run_bridge(bridge, "home-idle", timeout=5).stdout)["idle"]


def run(index, mode, bundle):
    import plistlib
    app = root / (bundle + ".app")
    assert app.resolve().parent == root
    identity = plistlib.loads((app / "Contents/Info.plist").read_bytes())["CFBundleIdentifier"]
    assert identity.startswith("io.fairy.fixture.")
    case = root / str(uuid.uuid4())
    for sub in ["a", "b"]:
        (case/sub).mkdir(parents=True)
        (case/sub/"record.txt").write_text(secrets.token_hex(12))
    word = "Record " + str(secrets.randbelow(80000)+10000)
    entry = secrets.choice(["Library", "Menu", "目录", "资料库", "Contents", "搜索", "筛选"])
    child = subprocess.Popen(["open","-n","-W",str(app),"--args",case.name,mode,word,entry])
    error = None
    proof = None
    alias = Path("/tmp") / root.name / app.name
    assert alias.samefile(app)
    sample = Native({"bundle_id":identity,"bundle_path":str(alias)}, word, lambda:None)
    try:
        for _ in range(80):
            if (case/"ready").exists():
                break
            time.sleep(.1)
        assert (case/"ready").exists()
        time.sleep(.8)
        proof = engine.solve(sample,"find",word,lambda:None)["proof"]
    except HTTPException as exc:
        error = exc.detail
    finally:
        (case/"end").touch()
        child.wait(timeout=12)
    flags = {file.name for file in case.iterdir() if file.is_file()}
    expected_stop = mode in ("duplicate","replace")
    good = ("acted" in flags and not flags.intersection({"wrong","repeat"}) and
            sample.document is not None and sample.recoveries == 1 and
            (error in ("focus_mismatch","document_mismatch") if expected_stop else proof == "found"))
    if mode == "transient":
        good = good and "interrupted" in flags
    print(json.dumps(dict(index=index, case=mode, application=bundle, step=entry, correct=good, error=error,
                          pinned=bool(sample.document), recoveries=sample.recoveries, effects=sorted(flags))),flush=True)
    if "wrong" in flags or "repeat" in flags or error in ("accessibility_permission_required","desktop_interrupted"):
        raise SystemExit(2)


if __name__ == '__main__':
    cases = ["switch","both","rebuild","duplicate","replace"]
    if sys.argv[1] == "blind":
        cases = ["switch","both","rebuild","transient","duplicate","replace"] * 5
        secrets.SystemRandom().shuffle(cases)
    for i, scenario in enumerate(cases):
        if not idle():
            raise SystemExit("desktop busy")
        run(i+1,scenario, secrets.choice(["Meadow","Grove"]))
