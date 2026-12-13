"""V7 desktop trust boundaries and evidence, with no real GUI or accounts."""

import json
import socket
import stat
import subprocess
import threading
from pathlib import Path

import pytest
from fairy import bridge_process
from fairy.mac_bridge import MacBridge
from fastapi import HTTPException


_WAIT_RACE = "Unable to block on applications (initial call to kevent() failed: No such process)"


@pytest.mark.parametrize(
    "reply,launcher_error,ok",
    [
        ('{"idle":true}', _WAIT_RACE, True),
        ('{"bridge":"fairy-mac-bridge"}', _WAIT_RACE, True),
        ("", _WAIT_RACE, False),
        ('{"idle":true', _WAIT_RACE, False),
        ('{"idle":true}{"idle":false}', _WAIT_RACE, False),
        ('{"error":"focus_mismatch"}', _WAIT_RACE, False),
        ('{"idle":true}', "launch failed", False),
        ("null", _WAIT_RACE, False),
    ],
)
def test_completed_one_shot_app_may_exit_before_open_registers_wait(
    tmp_path, monkeypatch, reply, launcher_error, ok
):
    target = tmp_path / "Fairy Desktop.app/Contents/MacOS/FairyMacBridge"
    target.parent.mkdir(parents=True)
    target.touch()
    calls = []

    def launch(args, **kwargs):
        calls.append(args)
        Path(args[args.index("--stdout") + 1]).write_text(reply)
        return subprocess.CompletedProcess(args, 1, "", launcher_error + "\n")

    monkeypatch.setattr(subprocess, "run", launch)
    result = bridge_process.run_bridge(target, "status", timeout=3)
    assert (result.returncode == 0) is ok
    assert len(calls) == 1


def test_messaging_streams_stay_in_memory_and_launch_once(tmp_path, monkeypatch):
    target = tmp_path / "Fairy Desktop.app/Contents/MacOS/FairyMacBridge"
    target.parent.mkdir(parents=True)
    target.touch()
    calls = []
    stages = []

    def answer(endpoint):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(str(endpoint))
            reader = client.makefile("rb")
            client.sendall(b'{"phase":"ready","protocol":"native-v1","command":"wechat-read"}\n')
            assert reader.readline() == b'{"target":"do-not-log-this-name"}\n'
            client.sendall(b'{"phase":"check"}\n')
            receipt = json.loads(reader.readline())
            assert receipt["permit"] == "check" and 0 < receipt["ms"] <= 2000
            client.sendall(b'{"messages":["ok"]}\n')

    def launch(args, **kwargs):
        calls.append(args)
        assert "do-not-log-this-name" not in str(args)
        assert "FAIRY_TOKEN" not in kwargs["env"]
        assert args[-2] == "wechat-read"
        channel = Path(args[-1])
        if bridge_process.sys.platform == "darwin":
            assert str(channel).startswith("/private/tmp/fairy-ipc-")
        assert stat.S_ISSOCK(channel.stat().st_mode)
        assert channel.parent.stat().st_mode & 0o077 == 0
        threading.Thread(target=answer, args=(channel,), daemon=True).start()
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(
        bridge_process, "_is_bridge_peer", lambda sock, path: path == target.resolve()
    )
    monkeypatch.setenv("FAIRY_TOKEN", "do-not-log-this-name")
    monkeypatch.setattr(subprocess, "run", launch)
    result = bridge_process.run_private_bridge(
        target,
        "wechat-read",
        payload='{"target":"do-not-log-this-name"}',
        timeout=4,
        authorize=lambda stage: stages.append(stage) or 10,
    )
    assert json.loads(result.stdout) == {"messages": ["ok"]}
    assert result.returncode == 0 and len(calls) == 1
    assert not Path(calls[0][-1]).exists()
    assert stages == ["payload", "check"]
    for command, payload in [
        ("ax-tree", "{}"),
        ("wechat-send", "{}\n{}"),
        ("wechat-read", "a" * 9000),
    ]:
        with pytest.raises(ValueError):
            bridge_process.run_private_bridge(target, command, payload=payload, timeout=4)
    assert len(calls) == 1


@pytest.mark.parametrize("explicit", [True, False])
def test_general_tree_cannot_access_wechat(monkeypatch, explicit):
    bundle = "com.tencent.xinWeChat"
    monkeypatch.setattr(
        MacBridge,
        "_helper_status",
        staticmethod(lambda: {"applications": [{"bundle_id": bundle, "active": True}]}),
    )
    with pytest.raises(HTTPException, match="wechat_scope_required"):
        MacBridge(None).ax_tree(bundle if explicit else None)


@pytest.mark.parametrize("case", ["probe", "wrong_order", "revoked"])
def test_private_protocol_is_ordered_and_revocable(tmp_path, monkeypatch, case):
    target = tmp_path / "Fairy Desktop.app/Contents/MacOS/FairyMacBridge"
    target.parent.mkdir(parents=True)
    target.touch()
    approvals = []
    request = "{}" if case == "probe" else '{"target":"mock"}'

    def respond(endpoint):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.connect(endpoint)
            client.settimeout(2)
            client.sendall(b'{"phase":"ready","protocol":"native-v1","command":"wechat-read"}\n')
            reader = client.makefile("rb")
            assert reader.readline().decode().strip() == request
            if case == "probe":
                client.sendall(b'{"error":"wechat_chat_unverified"}\n')
            else:
                phase = "press" if case == "wrong_order" else "check"
                client.sendall(json.dumps({"phase": phase}).encode() + b"\n")
                assert not reader.readline()

    def launch(args, **kwargs):
        threading.Thread(target=respond, args=(args[-1],), daemon=True).start()
        return subprocess.CompletedProcess(args, 0)

    def authorize(stage):
        approvals.append(stage)
        return 5 if stage == "payload" else 0

    monkeypatch.setattr(bridge_process, "_is_bridge_peer", lambda *_: True)
    monkeypatch.setattr(subprocess, "run", launch)
    options = {} if case == "probe" else {"authorize": authorize}
    if case == "wrong_order":
        with pytest.raises(ValueError):
            bridge_process.run_private_bridge(
                target, "wechat-read", payload=request, timeout=4, **options
            )
        assert approvals == ["payload"]
    else:
        result = bridge_process.run_private_bridge(
            target, "wechat-read", payload=request, timeout=4, **options
        )
        assert result.returncode
        if case == "probe":
            assert result.stderr == "wechat_chat_unverified" and approvals == []
        else:
            assert result.stderr == "wechat_authorization_expired" and approvals == [
                "payload",
                "check",
            ]


@pytest.mark.parametrize("protocol", [None, "native-v1"])
def test_status_does_not_advertise_unconfirmed_chat_support(monkeypatch, protocol):
    bridge = MacBridge(None)
    monkeypatch.setattr(bridge, "_config", lambda: {})
    monkeypatch.setattr(bridge, "_sw_vers", lambda: (None, None))
    monkeypatch.setattr(
        bridge,
        "_helper_status",
        lambda: {"wechat_read": True, "wechat_send": True, "wechat_protocol": protocol},
    )
    status = bridge.status()
    assert status["wechat_read"] is status["wechat_send"] is bool(protocol)


def test_local_peer_identity_uses_executable_and_uid():
    import sys
    import tempfile

    import psutil

    if sys.platform != "darwin":
        pytest.skip("macOS LOCAL_PEERPID")
    with tempfile.TemporaryDirectory(dir="/private/tmp") as directory:
        endpoint = str(Path(directory, "test-socket"))
        with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
            server.bind(endpoint)
            server.listen(1)
            client.connect(endpoint)
            peer, _ = server.accept()
            with peer:
                assert bridge_process._is_bridge_peer(peer, Path(psutil.Process().exe()))
                assert not bridge_process._is_bridge_peer(peer, Path(directory))


def test_mock_send_requires_separate_check_write_and_press_permissions(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    target = tmp_path / "Fairy Desktop.app/Contents/MacOS/FairyMacBridge"
    target.parent.mkdir(parents=True)
    target.touch()
    stages = []

    def answer(endpoint):
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(3)
            client.connect(endpoint)
            client.sendall(b'{"phase":"ready","protocol":"native-v1","command":"wechat-send"}\n')
            with client.makefile("rb") as reader:
                assert reader.readline() == b'{"mock":true}\n'
                for stage in ("check", "write", "press"):
                    client.sendall(json.dumps({"phase": stage}).encode() + b"\n")
                    frame = json.loads(reader.readline())
                    assert frame["permit"] == stage and 0 < frame["ms"] <= 800
                client.sendall(b'{"verification":"outcome_unknown"}\n')

    # The target is an empty temporary file and no process is launched.
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = []

        def launch(args, **kwargs):
            pending.append(workers.submit(answer, args[-1]))
            return subprocess.CompletedProcess(args, 0)

        monkeypatch.setattr(bridge_process, "_is_bridge_peer", lambda *_: True)
        monkeypatch.setattr(subprocess, "run", launch)
        result = bridge_process.run_private_bridge(
            target,
            "wechat-send",
            payload='{"mock":true}',
            timeout=4,
            authorize=lambda stage: stages.append(stage) or 0.8,
        )
        pending[0].result()
    assert len(pending) == 1
    assert stages == ["payload", "check", "write", "press"]
    assert json.loads(result.stdout) == {"verification": "outcome_unknown"}
