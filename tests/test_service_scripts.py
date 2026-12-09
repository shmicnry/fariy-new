import os
import subprocess
from pathlib import Path

import pytest


@pytest.mark.parametrize("name,command", [("worker", "logs"), ("api", "logs"), ("backup", "status")])
def test_service_diagnostics_without_runtime(tmp_path, name, command):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    (tmp_path / "launchctl").write_text("#!/bin/sh\nexit 1\n")
    (tmp_path / "launchctl").chmod(0o700)
    backups = tmp_path / "backups"
    backups.mkdir()
    evidence = "fairy-test.dump" if name == "backup" else "runtime diagnostic"
    if name == "backup":
        (backups / evidence).touch()
    else:
        (tmp_path / f"{name}.log").write_text(evidence)

    env = {
        **os.environ, "FAIRY_APP_SUPPORT": str(tmp_path), "FAIRY_PYTHON": str(tmp_path / "missing"),
        "FAIRY_LOG_DIR": str(tmp_path), "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"],
    }
    result = subprocess.run(["sh", scripts / f"fairy_{name}_service.sh", command],
                            env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    assert evidence in result.stdout
