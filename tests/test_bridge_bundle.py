"""The same signed app must handle both permission probes and desktop actions."""

import json
import subprocess
from pathlib import Path

import pytest
from fastapi import HTTPException

from fairy.home_desktop import HomeDesktop, desktop_idle
from fairy.mac_bridge import MacBridge


@pytest.fixture(params=["FairyMacBridge.app", "Fairy Desktop.app", "Fairy Study Test.app"])
def bundled(tmp_path, monkeypatch, request):
    app = tmp_path / "User Applications" / request.param
    binary = app / "Contents/MacOS/FairyMacBridge"
    binary.parent.mkdir(parents=True)
    binary.touch()
    helper = tmp_path / "FairyMacBridge"
    helper.symlink_to(binary)
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    monkeypatch.setenv("FAIRY_TOKEN", "not-for-the-app")
    monkeypatch.setattr(
        MacBridge, "_config", lambda self: {"mac_execute": True, "mac_allowed_apps": ["Calculator"]}
    )
    calls = []

    def launch(argv, **kwargs):
        assert argv[0] == "/usr/bin/open"
        assert {"-n", "-g", "-W"} <= set(argv)
        assert "FAIRY_TOKEN" not in kwargs["env"] and not kwargs.get("shell")
        assert argv[argv.index("--args") - 1] == str(app)
        paths = [Path(argv[argv.index(flag) + 1]) for flag in ("--stdin", "--stdout", "--stderr")]
        src, out, err = paths
        assert all(p.parent == src.parent and p.stat().st_mode & 0o077 == 0 for p in paths)
        assert src.parent.stat().st_mode & 0o077 == 0
        args = argv[argv.index("--args") + 1 :]
        calls.append((args, src.parent))
        if args == ["status"]:
            result = {"bridge": "fairy-mac-bridge", "tcc": {"accessibility": True}}
        elif args == ["home-idle"]:
            result = {"idle": True}
        elif args == ["ax-tree", "com.apple.calculator"]:
            result = {"nodes": []}
        else:
            assert args == ["home"]
            assert "com.apple.calculator" not in argv
            body = json.loads(src.read_text())
            assert body["bundle_id"] == "com.apple.calculator"
            if body["action"] == "click":
                err.write_text("unsafe_focus\n")
                return subprocess.CompletedProcess(argv, 0, "", "")
            if body["action"] == "open":
                raise subprocess.TimeoutExpired(argv, 15)
            result = {
                **body,
                "focus_verified": True,
                "verification": "foreground_observed",
                "observation": "",
            }
        out.write_text(json.dumps(result))
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", launch)
    yield calls
    assert all(not work.exists() for _, work in calls)


def test_bundle_uses_launch_services_for_probes_and_actions(bundled):
    assert MacBridge._helper_status()["tcc"]["accessibility"]
    assert desktop_idle()
    assert MacBridge(None).ax_tree("com.apple.calculator")["nodes"] == []
    result = HomeDesktop(None).perform("desktop", "observe", application="Calculator")
    assert result["verification"] == "foreground_observed"
    assert [args[0] for args, _ in bundled] == ["status", "home-idle", "status", "ax-tree", "home"]


@pytest.mark.parametrize(("action", "reason"), [("click", "unsafe_focus"), ("open", "mac_home_timeout")])
def test_app_failure_is_propagated_without_repeating_an_action(bundled, action, reason):
    with pytest.raises(HTTPException, match=reason):
        HomeDesktop(None).perform(
            "desktop", action, application="Calculator", control="7" if action == "click" else ""
        )
    assert len(bundled) == 1
