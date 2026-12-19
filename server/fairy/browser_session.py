"""One public Chrome window per owner request. No access to an existing profile."""
import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import threading
import time

from . import desktop_control, embodiment, home, web_search
from .mac_bridge import chrome_allowed
from .store import view

GATES = {"login": "登录", "verification": "本人验证", "permission": "特殊授权"}


def authorization(service):
    with service.db.sessions() as s:
        paused, revision = desktop_control.state(s)
        host = embodiment.authority(s)
        if paused or not embodiment.matches(host) or not home.host_active(s):
            return
        prefs, _ = home.preferences(s)
        if not chrome_allowed(service, s, prefs):
            return
        config = next((r for r in service.rows(s, "config") if r.status == "active"), None)
        if config:
            return view(host)["epoch"], revision, prefs.revision, config.revision


class Window:
    def __init__(self, url, grant):
        self.url = url
        self.grant = grant
        self.expires = time.monotonic() + 180
        self.process = subprocess.Popen([
            "/opt/homebrew/bin/node", str(Path(__file__).with_name("page_observer.cjs")),
            str(web_search._RUNTIME), "--interactive"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={"HOME": str(Path.home()), "PATH": "/opt/homebrew/bin:/usr/bin:/bin"}, start_new_session=True)

    def close(self):
        p = self.process
        if p.poll() is None:
            try:
                p.stdin.close()
                p.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    os.killpg(p.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
                p.wait(timeout=3)

    def _exchange(self, command):
        p = self.process
        p.stdin.write(command.encode() + b"\n")
        p.stdin.flush()
        line = p.stdout.readline(2_000_001)
        if line.endswith(b"\n"):
            data = json.loads(line)
            if isinstance(data, dict):
                return data

    async def exchange(self, command, valid):
        task = asyncio.create_task(asyncio.to_thread(self._exchange, command))
        try:
            async with asyncio.timeout(26):
                while not task.done():
                    await asyncio.wait([task], timeout=0.6)
                    if not valid():
                        return
                return task.result()
        except (OSError, ValueError, TimeoutError):
            return
        finally:
            if not task.done():
                task.cancel()


_lock = threading.Lock()
_pending = {}


def discard(service, turn_id):
    with _lock:
        window = _pending.pop((service, turn_id), None)
    if window:
        window.close()


def retain(service, turn_id, window):
    with _lock:
        key = service, turn_id
        if key in _pending or len(_pending) >= 2:
            return False
        _pending[key] = window
    def monitor():
        while True:
            time.sleep(2)
            with _lock:
                if _pending.get(key) is not window:
                    return
            try:
                if time.monotonic() < window.expires and authorization(service) == window.grant:
                    continue
            except Exception:
                pass  # The host can disappear during shutdown. Close the window.
            discard(service, turn_id)
            return

    threading.Thread(target=monitor, daemon=True).start()
    return True


async def open_page(grant, valid, **request):
    if not web_search._RUNTIME.joinpath("node_modules/playwright-core").is_dir() or not valid():
        return None, None
    try:
        window = Window(request["corrected"] or request["url"], grant)
    except OSError:
        return None, None
    keep = False
    try:
        data = await window.exchange(json.dumps(dict(request, visible=True)), valid)
        keep = bool(data and data.get("waiting") and data.get("gate") in GATES)
        if keep:
            window.expires = time.monotonic() + 180
        return data, window if keep else None
    finally:
        if not keep:
            await asyncio.to_thread(window.close)


async def resume(service, turn_id, valid, cancel=False):
    with _lock:
        window = _pending.pop((service, turn_id), None)
    if not window:
        return
    try:
        def allowed():
            return (time.monotonic() < window.expires and valid()
                    and authorization(service) == window.grant)
        if cancel or not allowed():
            return
        result = await window.exchange("resume", allowed)
        if result and allowed() and not result.get("blocked"):
            for frame in result.get("attempts", []):
                if frame.get("key") == "resume" and frame.get("url") == window.url:
                    return frame
    finally:
        await asyncio.to_thread(window.close)
