from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fairy import software_skills as skills


def test_switch_only_between_live_task_members_and_never_repeat_mutations():
    calls, current = [], [1]

    def surface(pid):
        seal = dict(pid=pid, bundle=str(pid), path="/x", window=f"{pid}:10", stamp="a"*64)
        def exchange(action, **kwargs):
            calls.append(action)
            if action == "resume":
                assert kwargs["peer"]["pid"] == current[0]
                current[0] = pid
            if action == "resize" or current[0] != pid:
                raise HTTPException(409, "focus_mismatch")
            return dict(seal=seal, window=seal["window"], width=800, height=500)
        return SimpleNamespace(exchange=exchange, base=dict(expectedPID=pid, bundle=str(pid), path="/x"),
                               window=None, document=None, check=lambda: None)
    group = skills.TaskWindows()
    a,b = surface(1),surface(2)
    group.pin(a)
    current[0] = 2
    group.pin(b)
    assert group.focus(a)["width"] == 800 and current[0] == 1
    with pytest.raises(HTTPException):
        group.resize(a, 750)
    assert calls.count("resize") == 1
    with pytest.raises(HTTPException):
        group.focus(surface(3))
    assert calls.count("resume") == 1


def test_no_activation_on_unknown_error_or_revoked_lease():
    g = skills.TaskWindows()
    with pytest.raises(HTTPException):
        g.pin(SimpleNamespace(base={},window=None))


@pytest.mark.parametrize("reason", ["desktop_interrupted", "login_required", "document_mismatch", "unsafe_focus"])
def test_never_reactivate_on_interrupt_or_changed_document(reason):
    from unittest.mock import Mock
    group = skills.TaskWindows()
    members = []
    for pid in (10, 11):
        seal = dict(pid=pid,bundle=str(pid),path="/x",window=f"{pid}:1",stamp="c"*64)
        s = SimpleNamespace(base=dict(expectedPID=pid,bundle=str(pid),path="/x"), check=Mock(),
                            exchange=Mock(return_value=dict(window=seal["window"],seal=seal)),window=None)
        group.pin(s)
        members.append(s)
    members[0].exchange.side_effect = HTTPException(409, reason)
    with pytest.raises(HTTPException) as stopped:
        group.focus(members[0])
    assert stopped.value.detail == reason and group.switches == 0
    assert members[0].exchange.call_count == 2 and members[1].exchange.call_count == 1


def test_peer_revoked_between_observation_and_recovery():
    from unittest.mock import Mock
    g = skills.TaskWindows()
    a, b = [SimpleNamespace(base=dict(expectedPID=i,bundle=str(i),path="/x"), check=Mock(),
                            exchange=Mock(),window=None) for i in (20,21)]
    for member in (a,b):
        pid = member.base["expectedPID"]
        seal = dict(pid=pid,bundle=str(pid),path="/x",window=f"{pid}:3",stamp="c"*64)
        member.exchange.return_value = dict(window=seal["window"],seal=seal)
        g.pin(member)
    a.exchange.side_effect = HTTPException(409,"focus_mismatch")
    b.check.side_effect = HTTPException(409,"home_stopped")
    with pytest.raises(HTTPException) as stopped:
        g.focus(a)
    assert stopped.value.detail == "home_stopped"
    assert a.exchange.call_count == 2 and g.switches == 0


def test_engine_discards_previous_snapshot_after_pair_reacquisition(monkeypatch):
    import json
    from uuid import uuid4
    from fairy import software_engine

    focus = [None]
    actions = []
    # Unbroken 7+ digit runs are intentionally denied even inside random hex.
    targets = {pid: f"item{pid}x{uuid4().hex[:6]}" for pid in (247, 352)}

    def exchange(*args, payload, **kwargs):
        msg = json.loads(payload)
        pid, action = msg["expectedPID"], msg["action"]
        actions.append(action)
        receipt = dict(window=f"{pid}:7")
        if action == "resume":
            assert msg["peer"]["pid"] == focus[0]
            focus[0] = pid
        if pid != focus[0]:
            return SimpleNamespace(returncode=1, stderr="focus_mismatch")
        if action == "snapshot":
            receipt.update(nodes=[dict(role="text", name=targets[pid])], truncated=False)
        else:
            receipt.update(seal=dict(bundle=msg["bundle"], path=msg["path"], pid=pid,
                                     window=receipt["window"], stamp="d"*64))
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt))

    monkeypatch.setattr(skills, "mac_bridge_helper", lambda: "test")
    monkeypatch.setattr(skills, "run_bridge", exchange)
    g = skills.TaskWindows()
    apps = []
    for pid, word in targets.items():
        focus[0] = pid
        s = skills.Native(dict(bundle_id="test."+word,bundle_path="/test/"+word), word, lambda:None)
        s.base["expectedPID"] = pid
        g.pin(s)
        apps.append(s)
    for surface in apps*2:
        result = software_engine.solve(surface, "find", surface.subject, lambda:None)
        assert result["proof"] == "found" and result["repairs"] == 1
    assert actions.count("resume") == actions.count("snapshot") == 4
    assert not {"press", "resize"}.intersection(actions)


def test_reacquisition_does_not_relax_sensitive_query_filter():
    from fairy import software_engine
    assert not software_engine.subject_ok("ab1234567")
    assert software_engine.subject_ok("item247x123456")


def test_recover_from_a_different_pinned_peer_but_never_unknown_foreground():
    foreground = [None]
    activated = []
    group = skills.TaskWindows()

    def pin(pid):
        foreground[0] = pid
        seal = dict(pid=pid, bundle=str(pid), path="/x", window=f"{pid}:11", stamp="c"*64)

        def exchange(action, **kwargs):
            if action == "resume":
                assert kwargs["peer"]["pid"] == foreground[0]
                activated.append((foreground[0], pid))
                foreground[0] = pid
            if foreground[0] != pid:
                raise HTTPException(409, "focus_mismatch")
            return dict(seal=seal, window=seal["window"])

        surface = SimpleNamespace(base=dict(expectedPID=pid,bundle=str(pid),path="/x"),
                                  window=None, exchange=exchange, check=lambda: None)
        group.pin(surface)
        return surface

    a, b, c = map(pin, (10, 11, 12))
    foreground[0] = 10
    group.focus(b)
    foreground[0] = 12
    group.focus(b)
    foreground[0] = 999
    with pytest.raises(HTTPException) as stopped:
        group.focus(a)
    assert stopped.value.detail == "focus_mismatch"
    assert activated == [(10, 11), (12, 11)] and group.switches == 2
