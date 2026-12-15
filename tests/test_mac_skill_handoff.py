"""No host desktop calls. Simulate takeover on either side of the asynchronous bridge."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fairy import desktop_control, mac_bridge, skills


@pytest.mark.parametrize(
    ("implementation", "after_dispatch"),
    [("mac_open_app", False), ("mac_ax_tree", False), ("mac_ax_tree", True)],
)
def test_skill_rejects_takeover_even_after_immediate_release(
    owner_app, monkeypatch, implementation, after_dispatch
):
    app, client = owner_app
    monkeypatch.setattr("fairy.home.machine_id", lambda: "test-host")
    root = "/v2/skills/registry"
    skill = next(s for s in client.get(root).json() if s["implementation"] == implementation)
    path = root + "/" + skill["id"]
    installed = client.post(path + "/install").raise_for_status().json()
    client.post(path + "/grant", json={
        "revision": installed["revision"], "permissions": skill["permissions"], "expires_minutes": 5,
    }).raise_for_status()
    client.put("/v2/config", json={
        "revision": 0, "mac_execute": True, "mac_allowed_apps": ["com.apple.TextEdit"],
    }).raise_for_status()

    launch = Mock(return_value=SimpleNamespace(returncode=0))
    inspect = Mock(return_value=SimpleNamespace(returncode=0, stdout='{"nodes":["private-content"]}'))
    monkeypatch.setattr(mac_bridge, "subprocess", SimpleNamespace(run=launch))
    monkeypatch.setattr(mac_bridge, "run_bridge", inspect)
    monkeypatch.setattr(mac_bridge, "mac_bridge_helper", lambda: "mock")
    monkeypatch.setattr(mac_bridge.MacBridge, "_helper_status", lambda self: {})
    monkeypatch.setattr(mac_bridge.MacBridge, "applications", lambda self: {"applications": []})

    async def intervene(fn, *args, **kwargs):
        if after_dispatch:
            result = fn(*args, **kwargs)
        db = app.state.db
        with db.tx() as session:
            paused = desktop_control.change(db, session, True, 0)
        with db.tx() as session:
            desktop_control.change(db, session, False, paused["revision"])
        return result if after_dispatch else fn(*args, **kwargs)

    monkeypatch.setattr(skills, "asyncio", SimpleNamespace(to_thread=intervene))
    response = client.post(path + "/invoke", json={"query": "com.apple.TextEdit"})
    launch.assert_not_called()
    assert inspect.call_count == int(after_dispatch)
    assert response.status_code == 409 and response.json()["detail"] == "desktop_paused"
    assert "private-content" not in response.text
    saved = app.state.service.list("skill_invocation")[-1]
    assert saved["status"] == "failed" and "result" not in saved
    assert saved["error"] == "desktop_paused" and "private-content" not in str(saved)
