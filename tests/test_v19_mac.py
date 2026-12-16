"""Synthetic V19 Mac transport and worker. No attached sensor, desktop or real prompts."""
import base64
import json
from contextlib import contextmanager
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from tests.test_desktop_control import control, status
from tests.test_desktop_plan import PAIR, approve, bridge, desk, read, send
from fairy import desktop_chat, home_tasks, mac_bridge_camera as camera, mac_bridge_live as live

ID = 'a' * 64
OTHER = 'b' * 64


def frame():
    return base64.b64decode("/9j/4AAQSkZJRgABAgAAAQABAAD//gAQTGF2YzYyLjExLjEwMAD/2wBDAAgEBAQEBAUFBQUFBQYGBgYGBgYGBgYGBgYHBwcICAgHBwcGBgcHCAgICAkJCQgICAgJCQoKCgwMCwsODg4RERT/xABLAAEBAAAAAAAAAAAAAAAAAAAACAEBAAAAAAAAAAAAAAAAAAAAABABAAAAAAAAAAAAAAAAAAAAABEBAAAAAAAAAAAAAAAAAAAAAP/AABEIABQAFAMBIgACEQADEQD/2gAMAwEAAhEDEQA/AJ/AAAAAAAB//9k=")


def inventory(monkeypatch, ids=(ID,), permission='granted'):
    data = dict(protocol='fairy-live-v1', permission=permission, devices=list(ids))
    stub = Mock(return_value=Mock(returncode=0, stdout=json.dumps(data)))
    monkeypatch.setattr(camera, 'run_bridge', stub)
    monkeypatch.setattr(camera, 'mac_bridge_helper', lambda: 'fixture')
    return stub


@contextmanager
def stream(replies, writes):
    def receive(limit=32768):
        value = replies.pop(0)
        if callable(value):
            value = value()
        return value

    yield lambda data: writes.append(json.loads(data)), receive, lambda: 1.0


def fake(monkeypatch, replies, command='camera-once'):
    writes = []
    sequence = [dict(protocol='fairy-live-v1', phase='ready', command=command), *replies]
    monkeypatch.setattr(live, 'private_stream', lambda *a, **kw: stream(sequence, writes))
    return writes


def test_v19_camera_discovery_rejects_ambiguous_devices_and_does_not_capture(monkeypatch):
    probe = inventory(monkeypatch, (ID, OTHER))
    result = camera.inventory()
    assert result['supported'] and result['permission'] == 'granted'
    assert result['cameras'] == [{'id': ID, 'label': '外接摄像头 1'}, {'id': OTHER, 'label': '外接摄像头 2'}]
    assert probe.call_args.args[1] == 'camera-inventory' and probe.call_count == 1
    for bad in ((ID, ID), ('private',), (True,), (ID.upper(),)):
        inventory(monkeypatch, bad)
        assert not camera.inventory()['supported']


@pytest.mark.parametrize('permission,ids,reason', [
    ('denied', (ID,), 'camera_permission_required'), ('unknown', (), 'camera_permission_required'),
    ('restricted', (ID,), 'camera_permission_required'), ('granted', (OTHER,), 'camera_offline')
])
def test_v19_camera_no_alternate_lens_or_fallback(monkeypatch, permission, ids, reason):
    inventory(monkeypatch, ids, permission)
    monkeypatch.setattr(live, 'private_stream', lambda *a: pytest.fail('no capture expected'))
    with pytest.raises(HTTPException, match=reason):
        camera.capture(ID, check=lambda: None)


def test_v19_camera_bytes_verified_exactly_once_and_only_after_handshake(monkeypatch):
    inventory(monkeypatch)
    data = frame()
    reply = dict(id=ID, jpeg=base64.b64encode(data).decode())
    writes = fake(monkeypatch, [dict(phase='capture'), dict(phase='release'), reply])
    check = Mock()
    assert camera.capture(ID, check=check) == data
    assert check.call_count >= 4
    assert writes[0] == {'id': ID}
    assert [w['permit'] for w in writes[1:]] == ['capture', 'release']
    assert all(0 < w['ms'] <= 2000 for w in writes[1:])
    for bad in (dict(reply, id=OTHER), dict(reply, jpeg='AAAA'), dict(reply, jpeg='???'), dict(reply, label='private')):
        fake(monkeypatch, [dict(phase='capture'), dict(phase='release'), bad])
        with pytest.raises(HTTPException, match='camera_unavailable'):
            camera.capture(ID, check=lambda: None)
    fake(monkeypatch, [reply])
    with pytest.raises(HTTPException, match='camera_unavailable'):
        camera.capture(ID, check=lambda: None)


def test_v19_camera_drop_late_frame_after_takeover(monkeypatch):
    inventory(monkeypatch)
    denied = False

    def invalidate():
        nonlocal denied
        denied = True
        return dict(id=ID, jpeg=base64.b64encode(frame()).decode())

    def check():
        if denied:
            raise HTTPException(409, 'desktop_paused')

    fake(monkeypatch, [dict(phase='capture'), dict(phase='release'), invalidate])
    with pytest.raises(HTTPException, match='desktop_paused'):
        camera.capture(ID, check=check)


def test_v19_plain_socket_cannot_authorize_duplicate_dispatch_or_omit_check(monkeypatch):
    for phases in (['dispatch'], ['read', 'dispatch', 'dispatch'], ['read']):
        writes = fake(monkeypatch, [*[dict(phase=p) for p in phases], {'verification': 'foreground_verified'}], 'home-live')
        with pytest.raises(HTTPException, match='mac_home_invalid_output|outcome_unknown'):
            live.home_action('fixture', {'action':'open'}, check=lambda: None)
        assert sum(w.get('permit') == 'dispatch' for w in writes) <= 1


def test_v19_revocation_when_native_peer_is_ready_prevents_dispatch(monkeypatch):
    stale = False

    def invalidate():
        nonlocal stale
        stale = True
        return {'phase':'dispatch'}

    def check():
        if stale:
            raise HTTPException(409, 'desktop_paused')

    writes = fake(monkeypatch, [dict(phase='read'), invalidate], 'home-live')
    with pytest.raises(HTTPException, match='desktop_paused'):
        live.home_action('fixture', {'action':'open'}, check=check)
    assert not any(w.get('permit') == 'dispatch' for w in writes)


def test_v19_handoff_explains_last_confirmed_in_flight_and_not_started(desk, monkeypatch):
    app, client, helper = desk
    send(client, PAIR)
    approve(client)
    helper.status['desktop_live'] = True

    def fake_step(_, request, *, check, before_issue):
        check()
        helper.calls.append(request)
        before_issue(request["action"])
        control(client, 'pause', 0).raise_for_status()
        raise HTTPException(503, 'outcome_unknown')

    monkeypatch.setattr(live, 'home_action', fake_step)
    assert home_tasks.tick(app.state.home)['status'] == 'unknown'
    state = status(client)
    info = state['attention']
    assert info['completed'] == 0 and info['uncertain'] == info['remaining'] == 1
    assert info['source'] == 'mac_window' and info['observed_at'] and '待核实' in info['summary']
    control(client, 'resume', state['revision']).raise_for_status()
    assert home_tasks.tick(app.state.home) is None and len(helper.calls) == 1


def test_v19_watching_rechecks_the_same_window_after_a_change(desk, monkeypatch):
    app, client, helper = desk
    send(client, '在 Mac 上连续观察抖音画面')
    approve(client)
    helper.status['desktop_live'] = True
    frames = [read(), read(), read(text_density='dense'), read(text_density='dense')]

    def fake_step(_, request, *, check, before_issue):
        check()
        helper.calls.append(request)
        payload = dict(request, verification='window_ocr_observed', focus_verified=True, **frames.pop(0))
        return json.dumps(payload)

    monkeypatch.setattr(live, 'home_action', fake_step)
    assert home_tasks.tick(app.state.home)['status'] == 'completed'
    assert len(helper.calls) == 4 and all(c['expected_window'] == '5:67' for c in helper.calls[1:])
    state = status(client)
    assert '文字较多' in state['vision']['summary'] and state['attention']['completed'] == 1
    assert '5:67' not in json.dumps(state)


def test_v19_point_is_independent_of_click_and_requires_new_bridge(desk):
    app, client, helper = desk
    command = desktop_chat.parse('在 Mac 上标出计算器的等号')
    assert command.steps[0].action == 'point' and command.steps[0].control == '='
    assert not desktop_chat.parse('在 Mac 上标出计算器的删除键')
    send(client, '在 Mac 上标出计算器的等号')
    approve(client)
    assert home_tasks.tick(app.state.home)['status'] == 'blocked' and not helper.calls


def test_native_write_has_not_been_issued_until_final_permit(desk, monkeypatch):
    app, client, helper = desk
    send(client, PAIR)
    approve(client)
    helper.status['desktop_live'] = True

    def cancel_before_grant():
        state = control(client, 'pause', 0).raise_for_status().json()
        helper.calls.append(state['attention'])
        return dict(phase='dispatch')

    writes = fake(monkeypatch, [dict(phase='read'), cancel_before_grant], 'home-live')
    home_tasks.tick(app.state.home)
    assert helper.calls[0]['uncertain'] == 0 and helper.calls[0]['remaining'] == 2
    assert not any(w.get('permit') == 'dispatch' for w in writes)


def test_live_condition_must_still_hold_in_fresh_window_when_authorizing_next_step(desk, monkeypatch):
    app, client, helper = desk
    send(client, '在 Mac 上观察抖音画面，如果看到暂停按钮就打开预览')
    approve(client)
    helper.status['desktop_live'] = True
    frames = [read(), read(), read(controls=['play'], playback='paused_hint')]

    def inspect(_, request, **kwargs):
        helper.calls.append(request)
        if request['action'] != 'scan':
            raise HTTPException(409, 'desktop_interrupted')
        payload = dict(request, verification='window_ocr_observed', focus_verified=True, **frames.pop(0))
        assert not request.get('expected_window') or request['expected_window'] == '5:67'
        return json.dumps(payload)

    monkeypatch.setattr(live, 'home_action', inspect)
    assert home_tasks.tick(app.state.home)['status'] == 'blocked'
    assert [request['action'] for request in helper.calls] == ['scan', 'scan', 'scan']
    assert not status(client)['vision']['stable']


@pytest.mark.parametrize("interrupt", [False, True])
def test_just_opened_calculator_settles_before_first_watch(monkeypatch, interrupt):
    from fairy import desktop_plan

    calls, waits = [], []
    monkeypatch.setattr(desktop_plan.desktop_control, "progress", lambda *args, **kwargs: None)
    monkeypatch.setattr(desktop_plan, "sleep", waits.append)

    def perform(self, activity, action, **kwargs):
        calls.append(action)
        if action == "open":
            return {"verification": "foreground_verified"}
        # AX and Quartz can disagree during the launch animation.
        if sum(waits) < 0.5:
            raise HTTPException(409, "document_mismatch")
        return {"visual_state": {"controls": ["keypad"], "regions": []}}

    def check():
        if interrupt and waits:
            raise HTTPException(409, "desktop_paused")

    monkeypatch.setattr(desktop_plan.HomeDesktop, "perform", perform)
    monkeypatch.setattr(desktop_plan.desktop_vision, "summary", lambda *args: {})
    steps = [dict(application="Calculator", activity="desktop", action=a) for a in ("open", "watch")]
    live_status = dict(desktop_guard=True, desktop_live=True, desktop_vision=True, screen_recording_permission=True)
    home = Mock()
    if interrupt:
        with pytest.raises(HTTPException, match="desktop_paused"):
            desktop_plan.execute(home, "plan", steps, live_status, check, check)
        assert calls == ["open"]
    else:
        result = desktop_plan.execute(home, "plan", steps, live_status, check, check)
        assert result["verification"] == "desktop_plan_verified"
        assert calls == ["open"] + ["scan"] * 6
