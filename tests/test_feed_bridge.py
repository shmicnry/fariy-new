"""Exercise the Python/native JSON boundary without running any browser or helper."""

import json
import subprocess
from types import SimpleNamespace

import pytest
from fairy import home, home_feed
from fairy.home_desktop import HomeDesktop
from fairy.home_policy import Action
from fastapi import HTTPException

from tests.test_home import action, setup

TARGET = "00812345678900012345678900012345"
SECRET = "synthetic-device-secret"
PAGE = f"https://www.douyin.com/video/{TARGET}?device_id={SECRET}"
SUMMARY = "识别到 8 处文字 · 播放 · 下一条"


@pytest.fixture
def bridge(monkeypatch, tmp_path):
    # Keep HomeDesktop.perform and run_bridge intact. Replace only the process boundary.
    helper = tmp_path / "TestBridge"
    helper.touch()
    monkeypatch.setenv("FAIRY_MAC_BRIDGE_EXECUTABLE", str(helper))
    monkeypatch.setenv("FAIRY_TOKEN", SECRET)
    monkeypatch.setattr(home_feed, "sleep", lambda _: None)
    monkeypatch.setattr(home, "machine_id", lambda: "synthetic-host")
    monkeypatch.setattr(
        home, "resources", lambda _: {"gui": True, "memory_mib": 4096, "free_mib": 4096}
    )
    monkeypatch.setattr(home.MacBridge, "status", lambda _: {"feed_evidence": True})
    cfg = {"mac_execute": True, "mac_allowed_apps": ["Safari", "Google Chrome", "WeChat"]}
    monkeypatch.setattr(home.MacBridge, "_config", lambda _: cfg)
    state = SimpleNamespace(desktop=HomeDesktop(None), calls=[], replies=[])

    def process(command, **kwargs):
        assert command == [str(helper), "home"]
        assert not kwargs.get("shell") and 0 < kwargs["timeout"] <= 30
        assert SECRET not in str(kwargs)
        request = json.loads(kwargs["input"])
        state.calls.append(request)
        assert state.replies, f"Unexpected command: {request['action']}"
        reply = state.replies.pop(0)
        if isinstance(reply, str):
            return subprocess.CompletedProcess(command, 1, "", PAGE + "\n" + reply)
        proof = {
            "open": "foreground_verified",
            "observe": "foreground_observed",
            "scan": "window_ocr_observed",
        }.get(request["action"], "input_posted_effect_unverified")
        result = {
            "activity": request["activity"],
            "action": request["action"],
            "bundle_id": request["bundle_id"],
            "focus_verified": True,
            "verification": proof,
            "observation": SUMMARY,
            # Extra data from a substituted helper is not native evidence.
            "document": PAGE,
            "query": SECRET,
            "device": SECRET,
            "inode": 76543,
            "private": {"url": PAGE},
            **reply,
        }
        return subprocess.CompletedProcess(command, 0, json.dumps(result), PAGE)

    monkeypatch.setattr("fairy.bridge_process.subprocess.run", process)
    return state


@pytest.mark.parametrize(
    "application,bundle", [("Safari", "com.apple.Safari"), ("Google Chrome", "com.google.Chrome")]
)
def test_native_request_has_only_pinned_target_and_public_id(bridge, application, bundle):
    bridge.replies = [{"post_id": TARGET}, {"post_id": "7"}, {"post_id": "8"}]
    opened = bridge.desktop.perform("douyin", "open", application=application, post_id=TARGET)
    after = bridge.desktop.perform("douyin", "next", application=application, post_id=TARGET)
    seen = bridge.desktop.perform("douyin", "observe", application=application)
    base = {"activity": "douyin", "bundle_id": bundle}
    assert bridge.calls == [
        dict(base, action="open", post_id=TARGET),
        dict(base, action="next", post_id=TARGET),
        dict(base, action="observe"),
    ]
    assert opened["post_id"] == TARGET and seen["post_id"] == "8"
    assert "post_id" not in after and after["verification"] == "input_posted_effect_unverified"
    for output in [opened, after, seen]:
        assert output["observation"] == SUMMARY
        assert SECRET not in str(output) and "76543" not in str(output)


INVALID_IDS = [
    0,
    123,
    False,
    True,
    None,
    [],
    {},
    "9" * 33,
    "１２",
    "٣",
    "1\n",
    "3 ",
    "+3",
    "1.2",
    PAGE,
    "9?x=1",
]


@pytest.mark.parametrize("post_id", INVALID_IDS)
def test_invalid_request_id_cannot_reach_native_open(bridge, post_id):
    bridge.replies = [{}]
    with pytest.raises(HTTPException) as caught:
        bridge.desktop.perform("douyin", "open", post_id=post_id)
    assert caught.value.status_code == 422
    assert bridge.calls == []


@pytest.mark.parametrize(
    "kind,operation",
    [("music", "open"), ("douyin", "observe"), ("douyin", "scan"), ("douyin", "previous")],
)
def test_public_id_cannot_be_attached_to_other_commands(bridge, kind, operation):
    with pytest.raises(HTTPException, match="mac_home_action_denied"):
        bridge.desktop.perform(kind, operation, post_id=TARGET)
    assert bridge.calls == []


@pytest.mark.parametrize("post_id", INVALID_IDS)
def test_native_output_never_coerces_a_private_or_malformed_identifier(bridge, post_id):
    bridge.replies = [{"post_id": post_id}]
    with pytest.raises(HTTPException, match="mac_home_invalid_output") as caught:
        bridge.desktop.perform("douyin", "observe")
    assert SECRET not in str(caught.value) and len(bridge.calls) == 1


@pytest.mark.parametrize("reply", [{"post_id": "987"}, {}, {"post_id": ""}])
def test_targeted_open_requires_the_same_post_in_the_native_response(bridge, reply):
    bridge.replies = [reply]
    with pytest.raises(HTTPException, match="document_mismatch"):
        bridge.desktop.perform("douyin", "open", post_id=TARGET)
    assert len(bridge.calls) == 1


@pytest.mark.parametrize(
    "invalid",
    [
        {"focus_verified": False},
        {"focus_verified": 1},
        {"focus_verified": "true"},
        {"activity": "desktop"},
        {"bundle_id": "com.google.Chrome"},
        {"action": "next"},
        {"verification": "input_posted_effect_unverified"},
        {"observation": [PAGE]},
    ],
)
def test_only_exact_foreground_evidence_is_accepted(bridge, invalid):
    bridge.replies = [{"post_id": TARGET, **invalid}]
    with pytest.raises(HTTPException, match="mac_home_invalid_output"):
        bridge.desktop.perform("douyin", "observe", application="Safari")


def test_untrusted_observation_must_not_leak_a_query_or_device_identifier(bridge):
    bridge.replies = [{"post_id": TARGET, "observation": SUMMARY + " · " + PAGE}]
    result = bridge.desktop.perform("douyin", "observe")
    assert result["post_id"] == TARGET
    assert SECRET not in str(result) and "https://" not in str(result)


@pytest.mark.parametrize(
    "error", ["document_mismatch", "focus_mismatch", "unsafe_focus", "login_required"]
)
def test_error_before_next_has_no_retry_or_sensitive_diagnostic(bridge, error):
    bridge.replies = [{"post_id": TARGET}] * 3 + [error]
    request = Action(activity="douyin", action="browse", post_id=TARGET, count=2)
    with pytest.raises(HTTPException, match=error) as caught:
        home_feed.browse(bridge.desktop, request, lambda: None, autonomous=False)
    assert SECRET not in str(caught.value)
    assert [call["action"] for call in bridge.calls] == ["open", "observe", "observe", "next"]
    assert bridge.calls[-1]["post_id"] == TARGET


def test_drift_while_dwelling_stops_before_any_keypress(bridge):
    bridge.replies = [{"post_id": TARGET}] * 2 + [{"post_id": "987"}]
    request = Action(activity="douyin", action="browse", post_id=TARGET, count=3)
    result = home_feed.browse(bridge.desktop, request, lambda: None, autonomous=False)
    assert result["post_ids"] == [TARGET] and result["verification"] == "feed_unverified"
    assert [call["action"] for call in bridge.calls] == ["open", "observe", "observe"]


@pytest.mark.parametrize(
    "hint, samples, confirmed",
    [
        ("111", ["111", "111"], True),
        (TARGET, [TARGET, "111", "111"], True),
        ("", ["", "111", "111"], True),
        ("", [TARGET, TARGET, "111"], False),
        ("111", [TARGET], False),
        ("111", ["111", TARGET], False),
        ("111", ["111", "222"], False),
        ("111", ["111", ""], False),
        (TARGET, ["111", "222"], False),
    ],
)
def test_only_consistent_post_transition_samples_count(bridge, hint, samples, confirmed):
    bridge.replies = [{"post_id": TARGET}] * 3 + [{"post_id": hint}]
    bridge.replies.extend({"post_id": sample} for sample in samples)
    request = Action(activity="douyin", action="browse", post_id=TARGET, count=2)
    result = home_feed.browse(bridge.desktop, request, lambda: None, autonomous=False)
    assert [call["action"] for call in bridge.calls] == [
        "open", "observe", "observe", "next", *(["observe"] * len(samples)),
    ]
    assert bridge.calls[3] == {
        "activity": "douyin", "action": "next", "bundle_id": "com.apple.Safari", "post_id": TARGET
    }
    assert result["verification"] == ("feed_verified" if confirmed else "feed_unverified")
    assert result["post_ids"] == ([TARGET, "111"] if confirmed else [TARGET])
    assert "hint" not in str(result) and SECRET not in str(result) and not bridge.replies


def test_login_during_confirmation_aborts_without_a_second_key(bridge):
    bridge.replies = [{"post_id": TARGET}] * 3 + [{"post_id": "111"}] * 2 + ["login_required"]
    request = Action(activity="douyin", action="browse", post_id=TARGET, count=2)
    with pytest.raises(HTTPException, match="login_required"):
        home_feed.browse(bridge.desktop, request, lambda: None, autonomous=False)
    assert [call["action"] for call in bridge.calls] == [
        "open", "observe", "observe", "next", "observe", "observe",
    ]


def test_invalid_transition_sample_is_never_consumed(bridge):
    bridge.replies = [{"post_id": TARGET}] * 3 + [{"post_id": PAGE}]
    request = Action(activity="douyin", action="browse", post_id=TARGET, count=2)
    with pytest.raises(HTTPException, match="mac_home_invalid_output") as caught:
        home_feed.browse(bridge.desktop, request, lambda: None, autonomous=False)
    assert SECRET not in str(caught.value)
    assert [call["action"] for call in bridge.calls] == ["open", "observe", "observe", "next"]


@pytest.mark.parametrize("conflict", [True, False])
def test_private_bridge_fields_are_not_persisted_or_visible_to_a_paired_device(
    owner_app, bridge, conflict
):
    app, client = owner_app
    setup(client, activities=["douyin"], desktop_enabled=True)
    device = (
        client.post(
            "/v2/devices", json={"name": "paired-test"}, headers={"Idempotency-Key": "pair"}
        )
        .raise_for_status()
        .json()
    )
    headers = {"Authorization": "Bearer " + device["token"]}
    cursor = client.get("/v2/events/head", headers=headers).json()["seq"]
    transition = ["111", "222"] if conflict else [TARGET, "222", "222"]
    bridge.replies = [{"post_id": TARGET}] * 3 + [{"post_id": value} for value in transition]
    args = {"activity": "douyin", "action": "browse", "post_id": TARGET, "count": 2}
    result = action(client, **args).raise_for_status().json()
    # The same-window sample (111) and the later observation (222) conflict.
    # Neither can now be recorded as the verified destination.
    if conflict:
        assert result["post_ids"] == [TARGET] and result["verification"] == "feed_unverified"
    else:
        assert result["post_ids"] == [TARGET, "222"] and result["verification"] == "feed_verified"
    responses = json.dumps(result) + client.get("/v2/home/status").text
    assert "transition_hint" not in responses and '"111"' not in responses and SECRET not in responses
    assert "111" not in result["post_ids"] and not bridge.replies
    headers["Idempotency-Key"] = "device-attempt"
    assert client.get("/v2/home/status", headers=headers).status_code == 403
    assert client.post("/v2/home/actions", json=args, headers=headers).status_code == 403
    for endpoint in [f"/v2/events?after={cursor}", "/v2/cognition/snapshot"]:
        data = client.get(endpoint, headers=headers).raise_for_status().text
        assert TARGET not in data and result["id"] not in data and SECRET not in data
    assert len(bridge.calls) == (5 if conflict else 6)
