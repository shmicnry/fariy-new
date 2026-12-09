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


@pytest.mark.parametrize("name", ["api", "worker", "backup"])
def test_legacy_install_respects_managed_storage(tmp_path, name):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    (tmp_path / "storage.json").write_text("{}")
    env = {**os.environ, "FAIRY_APP_SUPPORT": str(tmp_path), "FAIRY_LAUNCHD_DRY_RUN": "1"}
    result = subprocess.run(["sh", scripts / f"fairy_{name}_service.sh", "install"],
                            env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert "fairy_local.py" in result.stderr


def test_development_api_requires_explicit_state_alongside_bound_install(tmp_path):
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    (tmp_path / "storage.json").write_text("{}")
    env = {**os.environ, "FAIRY_APP_SUPPORT": str(tmp_path), "FAIRY_DATABASE_URL": "fixture",
           "FAIRY_TOKEN": "fixture"}
    env.pop("FAIRY_STATE_DIR", None)
    result = subprocess.run(["sh", scripts / "start_local_api.sh"], env=env, text=True, capture_output=True)
    assert result.returncode != 0
    assert not (tmp_path / "state").exists()
    assert "FAIRY_STATE_DIR" in result.stderr
