"""Only synthetic bridge replies. Never inspect a desktop, contact WeChat or send a message."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fairy import home_wechat as wechat
from fairy.store import Event, Record, Request
from sqlalchemy import select

from tests.test_home import setup

ROOT = "/v2/home/wechat"
BUNDLE = "com.tencent.xinWeChat"
NAME = "测试联系人甲"
TEXT = "本地模拟消息内容"
REPLY = "只展示最近一次对话"
PID = 82
CHAT = "a" * 64


@pytest.fixture
def isolate_login(monkeypatch, tmp_path):
    monkeypatch.setenv("FAIRY_WEB_PASSWORD_FILE", str(tmp_path / "fixture-password"))


@pytest.fixture
def env(isolate_login, owner_app, monkeypatch, tmp_path):
    app, client = owner_app
    monkeypatch.setattr("fairy.home.machine_id", lambda: "test-host")
    monkeypatch.setattr(
        "fairy.bridge_process.run_bridge", Mock(side_effect=AssertionError("unsafe bridge"))
    )
    monkeypatch.setattr(
        "fairy.mac_bridge.run_bridge", Mock(side_effect=AssertionError("unsafe bridge"))
    )
    monkeypatch.setattr(
        "fairy.home_desktop.run_bridge", Mock(side_effect=AssertionError("unsafe bridge"))
    )
    helper = tmp_path / "mock"
    monkeypatch.setattr(wechat, "mac_bridge_helper", lambda: helper)
    clock = [1000]
    monkeypatch.setattr(wechat, "monotonic", lambda: clock[0])
    status = {
        "wechat_read": True,
        "wechat_send": True,
        "wechat_protocol": "native-v1",
        "tcc": {"accessibility": True},
        "applications": [{"active": True, "hidden": False, "bundle_id": BUNDLE, "pid": PID}],
    }
    probe = Mock(return_value=status)
    monkeypatch.setattr(wechat.MacBridge, "_helper_status", staticmethod(probe))
    opener = Mock(return_value={"verification": "foreground_verified"})
    perform = wechat.HomeDesktop.perform
    monkeypatch.setattr(wechat.HomeDesktop, "perform", opener)
    read = {
        "bundle_id": BUNDLE,
        "pid": PID,
        "target": NAME,
        "direct": True,
        "chat_id": CHAT,
        "messages": [REPLY],
        "sidebar": "other conversation",
    }
    send = {"verification": "sent", "unexpected": "private output"}
    dispatches = []

    approval = Mock()

    def run(path, *args, timeout, payload, authorize):
        assert path == helper and args in (("wechat-send",), ("wechat-read",))
        assert 20 < timeout <= 40
        phases = ["payload", "check"] + (["write", "press"] if args[0] == "wechat-send" else [])
        for phase in phases:
            approval(phase)
            if authorize(phase) <= 0:
                code = (
                    "wechat_draft_remaining" if phase == "press" else "wechat_authorization_expired"
                )
                return subprocess.CompletedProcess(args, 1, "", code)
        if args[0] == "wechat-read":
            assert json.loads(payload) == {"target": NAME}
            return subprocess.CompletedProcess(args, 0, json.dumps(read), "")
        dispatches.append(json.loads(payload))
        return subprocess.CompletedProcess(args, 0, json.dumps(send), "")

    runner = Mock(side_effect=run)
    monkeypatch.setattr(wechat.bridge_process, "run_private_bridge", runner, raising=False)
    return SimpleNamespace(
        app=app,
        client=client,
        probe=probe,
        runner=runner,
        status=status,
        read=read,
        send=send,
        dispatches=dispatches,
        opener=opener,
        perform=perform,
        clock=clock,
        approval=approval,
    )


def allowed(env, application="WeChat"):
    setup(env.client, desktop_enabled=True, activities=["desktop"])
    env.client.put(
        "/v2/config",
        json={
            "revision": 0,
            "mac_allowed_apps": [application],
            "mac_execute": True,
        },
    ).raise_for_status()


def enable(env):
    allowed(env)
    return env.client.post(ROOT + "/enable", json={"enabled": True}).raise_for_status().json()


def read(env):
    return env.client.post(ROOT + "/read", json={"target": NAME}).raise_for_status().json()


def preview(env):
    record = read(env)
    return (
        env.client.post(
            ROOT + "/preview",
            json={
                "target": NAME,
                "text": TEXT,
                "token": record["token"],
            },
        )
        .raise_for_status()
        .json()
    )


def confirm(env, draft, **changes):
    data = {"target": NAME, "text": TEXT, "token": draft["token"], "confirmed": True}
    return env.client.post(ROOT + "/confirm", json={**data, **changes})


def test_explicit_enable_requires_owner_home_desktop_and_wechat_scope(env):
    c = env.client
    device = c.post(
        "/v2/devices", json={"name": "模拟设备"}, headers={"Idempotency-Key": "pair"}
    ).json()["token"]
    assert c.get(ROOT + "/status", headers={"Authorization": "Bearer " + device}).status_code == 403
    assert c.post(ROOT + "/enable", json={"enabled": True}).status_code != 200
    allowed(env, "Safari")
    assert c.post(ROOT + "/enable", json={"enabled": True}).status_code == 403
    c.put(
        "/v2/config", json={"revision": 1, "mac_execute": True, "mac_allowed_apps": ["微信"]}
    ).raise_for_status()
    assert c.post(ROOT + "/read", json={"target": NAME}).status_code == 403
    assert c.post(ROOT + "/enable", json={"enabled": False}).status_code == 422
    assert c.post(ROOT + "/enable", json={"enabled": True}).json()["enabled"]
    assert (
        c.post(
            ROOT + "/read", json={"target": NAME}, headers={"Authorization": "Bearer " + device}
        ).status_code
        == 403
    )
    assert c.get(ROOT + "/status").json()["enabled"]
    env.probe.assert_not_called()
    env.runner.assert_not_called()
    assert c.post(ROOT + "/disable").json()["enabled"] is False
    assert c.post(ROOT + "/open").status_code == 403
    env.opener.assert_not_called()


def test_old_bridge_offers_manual_open_without_tree_read(env):
    enable(env)
    env.status.pop("wechat_read")
    env.status.pop("wechat_send")
    denied = env.client.post(ROOT + "/read", json={"target": NAME})
    assert denied.json()["detail"] == "wechat_read_unavailable"
    env.runner.assert_not_called()
    assert env.client.post(ROOT + "/open").json()["verification"] == "foreground_verified"
    env.opener.assert_called_once_with("desktop", "open", application="WeChat")
    assert not env.dispatches


@pytest.mark.parametrize("renew", [False, True])
def test_open_cannot_cross_a_takeover_even_if_owner_reenables_wechat(env, monkeypatch, renew):
    enable(env)
    client = env.client

    def target(*args):
        desktop = "/v2/home/desktop"
        paused = client.post(desktop + "/pause", json={"revision": 0}).raise_for_status().json()
        client.post(desktop + "/resume", json={"revision": paused["revision"]}).raise_for_status()
        if renew:
            client.post(ROOT + "/enable", json={"enabled": True}).raise_for_status()
        return "WeChat", BUNDLE, ""

    monkeypatch.setattr(wechat.HomeDesktop, "perform", env.perform)
    monkeypatch.setattr(wechat.HomeDesktop, "_target", target)
    monkeypatch.setattr("fairy.home_desktop.mac_bridge_helper", lambda: "mock")
    opened = {"activity": "desktop", "action": "open", "bundle_id": BUNDLE,
              "verification": "foreground_verified", "focus_verified": True, "observation": ""}
    launch = Mock(return_value=subprocess.CompletedProcess([], 0, json.dumps(opened), ""))
    monkeypatch.setattr("fairy.home_desktop.run_bridge", launch)
    response = client.post(ROOT + "/open")
    launch.assert_not_called()
    assert response.status_code == 409 and response.json()["detail"] == "wechat_authorization_expired"
    assert client.get(ROOT + "/status").json()["enabled"] is renew
    if renew:
        monkeypatch.setattr(wechat.HomeDesktop, "_target", lambda *args: ("WeChat", BUNDLE, ""))
        assert client.post(ROOT + "/open").json() == {"verification": "foreground_verified"}
        launch.assert_called_once()
    assert not env.dispatches


@pytest.mark.parametrize(
    "change",
    [
        {"pid": 97},
        {"target": "同名群"},
        {"bundle_id": "com.apple.Music"},
        {"direct": False},
        {"direct": 1},
        {"messages": [{"text": REPLY}]},
    ],
)
def test_untrusted_or_changed_chat_rejected_without_disclosing_messages(env, change):
    enable(env)
    env.read.update(change)
    result = env.client.post(ROOT + "/read", json={"target": NAME})
    assert not result.is_success and REPLY not in result.text and NAME not in result.text
    assert not env.dispatches


@pytest.mark.parametrize("change", ["hidden", "duplicate", "denied", "background"])
def test_probe_must_confirm_one_foreground_wechat_before_read(env, change):
    enable(env)
    apps = env.status["applications"]
    if change == "hidden":
        apps[0]["hidden"] = True
    elif change == "duplicate":
        apps.append(dict(apps[0], pid=100))
    elif change == "denied":
        env.status["tcc"]["accessibility"] = False
    else:
        apps[0]["active"] = False
    assert not env.client.post(ROOT + "/read", json={"target": NAME}).is_success
    env.runner.assert_not_called()


def test_read_preview_then_confirm_is_exactly_once_and_leaves_no_records(env, caplog):
    enable(env)
    c = env.client
    response = c.post(ROOT + "/read", json={"target": NAME}).raise_for_status()
    assert "no-store" in response.headers["Cache-Control"]
    assert response.json()["messages"] == [REPLY] and response.json()["can_send"]
    assert "other conversation" not in response.text and CHAT not in response.text
    draft = preview(env)
    assert draft["text"] == TEXT and draft["target"] == NAME and 0 < draft["expires_in"] <= 60
    assert not env.dispatches
    with ThreadPoolExecutor(2) as pool:
        replies = list(pool.map(lambda _: confirm(env, draft), range(2)))
    assert sorted(r.status_code for r in replies) == [200, 409]
    assert next(r for r in replies if r.is_success).json() == {"verification": "outcome_unknown"}
    assert env.dispatches == [
        {"target": NAME, "pid": PID, "chat_id": CHAT, "token": draft["token"], "text": TEXT}
    ]
    with env.app.state.db.sessions() as s:
        storage = "".join(
            v
            for field in (Event.payload, Record.payload, Request.result)
            for v in s.scalars(select(field))
        )
    for private in (NAME, TEXT, REPLY, draft["token"], CHAT):
        assert private not in storage and json.dumps(private)[1:-1] not in storage
        assert private not in caplog.text


@pytest.mark.parametrize(
    "fault",
    [
        "cancel",
        "change_target",
        "change_text",
        "not_confirmed",
        "expire",
        "stopped",
        "disable",
        "revision",
        "new_read",
        "pid",
        "no_send",
    ],
)
def test_revoked_stale_or_modified_preview_never_sends(env, fault):
    enable(env)
    draft = preview(env)
    c = env.client
    changes = {}
    if fault == "cancel":
        c.post(ROOT + "/cancel", json={"token": draft["token"]}).raise_for_status()
    elif fault == "change_target":
        changes["target"] = "测试联系人乙"
    elif fault == "change_text":
        changes["text"] = "替换消息"
    elif fault == "not_confirmed":
        changes["confirmed"] = False
    elif fault == "expire":
        env.clock[0] += 61
    elif fault == "stopped":
        c.post("/v2/home/stop").raise_for_status()
    elif fault == "revision":
        c.put(
            "/v2/config", json={"revision": 1, "mac_allowed_apps": [BUNDLE], "mac_execute": True}
        ).raise_for_status()
    elif fault == "disable":
        c.post(ROOT + "/disable").raise_for_status()
    elif fault == "new_read":
        read(env)
    elif fault == "pid":
        env.status["applications"][0]["pid"] += 1
    elif fault == "no_send":
        env.status["wechat_send"] = False
    assert not confirm(env, draft, **changes).is_success
    assert not env.dispatches


def test_preview_requires_current_read_and_proven_identity(env):
    enable(env)
    env.read["chat_id"] = ""
    record = read(env)
    assert record["messages"] and not record["can_send"] and not record.get("token")
    env.read["chat_id"] = CHAT
    record = read(env)
    assert not confirm(env, record).is_success
    env.clock[0] += 121
    denied = env.client.post(
        ROOT + "/preview",
        json={
            "target": NAME,
            "text": TEXT,
            "token": record["token"],
        },
    )
    assert denied.status_code == 409 and not env.dispatches
    env.clock[0] += 900
    assert not env.client.get(ROOT + "/status").json()["enabled"]


@pytest.mark.parametrize("error", ["timeout", "unexpected", "unsafe", "malformed"])
def test_ambiguous_or_failed_send_consumes_the_token_without_retry(env, error):
    enable(env)
    draft = preview(env)
    if error == "timeout":
        env.runner.side_effect = subprocess.TimeoutExpired("wechat-send", 2)
    elif error == "unexpected":
        env.runner.side_effect = None
        env.runner.return_value = subprocess.CompletedProcess([], 1, "", TEXT)
    elif error == "unsafe":
        env.runner.side_effect = None
        env.runner.return_value = subprocess.CompletedProcess([], 1, "", "wechat_target_mismatch")
    else:
        env.send["verification"] = "pressed"
    response = confirm(env, draft)
    if error == "unsafe":
        assert response.status_code == 409 and response.json()["detail"] == "wechat_target_mismatch"
    else:
        assert response.json() == {"verification": "outcome_unknown"}
    assert TEXT not in response.text
    assert confirm(env, draft).status_code == 409
    assert env.runner.call_count == 2


@pytest.mark.parametrize("text", ["", " ", "A\nB", "A\tB", "A\u202eB", "x" * 501])
def test_draft_rejects_control_characters_and_oversized_text(env, text):
    enable(env)
    data = {"target": NAME, "token": read(env)["token"], "text": text}
    response = env.client.post(ROOT + "/preview", json=data)
    assert response.status_code == 422 and not env.dispatches


def test_failed_focus_probe_and_tampered_preview_are_single_use(env):
    enable(env)
    for fault in ("focus", "text"):
        draft = preview(env)
        if fault == "focus":
            env.status["applications"][0]["active"] = False
            assert confirm(env, draft).status_code == 409
            env.status["applications"][0]["active"] = True
        else:
            assert confirm(env, draft, text=TEXT + "变更").status_code == 409
        assert confirm(env, draft).status_code == 409
    assert not env.dispatches


def test_read_revalidated_before_disclosing_messages(env):
    enable(env)
    env.probe.side_effect = [env.status, {**env.status, "applications": []}]
    result = env.client.post(ROOT + "/read", json={"target": NAME})
    assert result.status_code == 409 and REPLY not in result.text
    assert not env.dispatches


@pytest.mark.parametrize("change", ["cancel", "expired", "config"])
def test_revocation_during_final_probe_prevents_dispatch(env, change):
    enable(env)
    draft = preview(env)

    def revoke():
        if change == "cancel":
            env.client.post(ROOT + "/cancel", json={"token": draft["token"]}).raise_for_status()
        elif change == "expired":
            env.clock[0] += 46
        else:
            env.client.put(
                "/v2/config", json={"revision": 1, "mac_allowed_apps": []}
            ).raise_for_status()
        return env.status

    env.probe.side_effect = revoke
    assert not confirm(env, draft).is_success
    assert not env.dispatches


def test_other_valid_owner_session_cannot_reuse_preview(env, monkeypatch):
    enable(env)
    draft = preview(env)
    monkeypatch.setattr("fairy.web_login.WebLogin.bearer_session", lambda *_: "other-owner-session")
    result = env.client.post(
        ROOT + "/confirm",
        headers={"Authorization": "Bearer second"},
        json={"target": NAME, "text": TEXT, "token": draft["token"], "confirmed": True},
    )
    assert result.status_code == 403
    assert not env.dispatches


def test_disable_while_checking_foreground_does_not_call_private_reader(env):
    enable(env)

    def revoke():
        env.client.post(ROOT + "/disable").raise_for_status()
        return env.status

    env.probe.side_effect = revoke
    assert env.client.post(ROOT + "/read", json={"target": NAME}).status_code == 403
    env.runner.assert_not_called()


def test_only_bounded_visible_text_returned_and_credentials_are_not_displayable(env):
    enable(env)
    env.read["messages"] = ["old"] * 3 + ["visible" * 80] * 6
    result = read(env)
    assert len(result["messages"]) == 6
    assert all(len(line) == 500 and "old" not in line for line in result["messages"])
    env.read["messages"] = ["bad \ud800"]
    assert env.client.post(ROOT + "/read", json={"target": NAME}).status_code == 409


def test_older_helper_claiming_capabilities_without_native_protocol_is_rejected(env):
    enable(env)
    env.status.pop("wechat_protocol")
    assert env.client.post(ROOT + "/read", json={"target": NAME}).status_code == 409
    env.runner.assert_not_called()


@pytest.mark.parametrize("fault", ["cancel", "disable", "expiry", "stop", "changed_scope"])
@pytest.mark.parametrize("stage", ["check", "write", "press"])
def test_revalidate_after_native_confirmation_and_before_each_effect(env, fault, stage):
    enable(env)
    draft = preview(env)
    c = env.client

    def pending(phase):
        if phase != stage:
            return
        if fault == "cancel":
            c.post(ROOT + "/cancel", json={"token": draft["token"]}).raise_for_status()
        elif fault == "disable":
            c.post(ROOT + "/disable").raise_for_status()
        elif fault == "expiry":
            env.clock[0] += 46
        elif fault == "stop":
            c.post("/v2/home/stop").raise_for_status()
        else:
            c.put("/v2/config", json={"revision": 1, "mac_allowed_apps": []}).raise_for_status()

    env.approval.side_effect = pending
    result = confirm(env, draft)
    assert result.status_code == 409
    if stage == "press":
        assert result.json()["detail"] == "wechat_draft_remaining"
    assert not env.dispatches and not confirm(env, draft).is_success


def test_cancel_pending_native_read_and_exclude_other_operations(env):
    enable(env)
    c = env.client

    def pending(phase):
        if phase != "check":
            return
        assert c.post(ROOT + "/read", json={"target": NAME}).status_code == 409
        assert c.post(ROOT + "/open").status_code == 409
        c.post(ROOT + "/cancel", json={}).raise_for_status()

    env.approval.side_effect = pending
    result = c.post(ROOT + "/read", json={"target": NAME})
    assert result.status_code == 409 and REPLY not in result.text
    env.opener.assert_not_called()


@pytest.mark.parametrize("kind", ["cookie", "bearer_logout", "bearer_refresh"])
def test_recheck_live_owner_login_before_press(env, kind, tmp_path):
    from fairy.web_login import WebLogin
    from fastapi.testclient import TestClient

    WebLogin(str(tmp_path / "fixture-password")).set_password("test-password")
    allowed(env)
    c = TestClient(env.app, headers={"Origin": "http://testserver"})
    path = "/auth/" if kind == "cookie" else "/api/v1/auth/"
    login = c.post(path + "login", json={"password": "test-password"}).raise_for_status().json()
    if kind != "cookie":
        c.headers["Authorization"] = "Bearer " + login["access_token"]
    env.client = c
    c.post(ROOT + "/enable", json={"enabled": True}).raise_for_status()
    draft = preview(env)

    def expire(phase):
        if phase == "press":
            c.post(path + ("refresh" if kind == "bearer_refresh" else "logout")).raise_for_status()

    env.approval.side_effect = expire
    assert not confirm(env, draft).is_success
    assert not env.dispatches


def test_sleep_or_wall_clock_jump_expires_preview_even_if_monotonic_did_not_advance(
    env, monkeypatch
):
    wall = [3000]
    monkeypatch.setattr(wechat, "time", lambda: wall[0], raising=False)
    enable(env)
    draft = preview(env)
    wall[0] += 500
    assert not confirm(env, draft).is_success
    assert not env.dispatches
