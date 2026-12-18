"""One short, locally generated exercise in a disposable profile. Never attach to a user window."""

import json
import os
import plistlib
import re
import secrets
import subprocess
import tempfile
import time
import wave
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import psutil

from . import home, live_priority, mac_bridge
from .service import fail


def _executable(app):
    bundle = Path(app["bundle_path"])
    contents = bundle / "Contents"
    with (contents / "Info.plist").open("rb") as stream:
        metadata = plistlib.load(stream)
    name = metadata.get("CFBundleExecutable")
    if not isinstance(name, str) or not name or "/" in name or name.startswith("."):
        return
    exe = contents / "MacOS" / name
    if (
        exe.resolve(strict=True) == exe
        and exe.is_file()
        and os.access(exe, os.X_OK)
        and metadata.get("CFBundleIdentifier") == app.get("bundle_id")
    ):
        return exe


def profile(app):
    """Discover profile support from installed resources. A GUI bundle alone proves nothing."""
    try:
        exe = _executable(app)
        if not exe:
            return
        contents = exe.parents[1]
        frameworks = contents / "Frameworks"
        product = contents / "Resources/app/product.json"
        if (
            product.is_file()
            and (frameworks / "Electron Framework.framework").is_dir()
            and product.resolve() == product
            and product.stat().st_size < 2**20
        ):
            meta = json.loads(product.read_bytes())
            if isinstance(meta, dict) and meta.get("applicationName") and meta.get("dataFolderName"):
                return "editor"
        with (contents / "Info.plist").open("rb") as stream:
            info = plistlib.load(stream)

        def declares(groups, key):
            return {
                value
                for item in info.get(groups, [])
                if isinstance(item, dict)
                for value in item.get(key, [])
                if isinstance(value, str)
            }

        if (
            not {"http", "https"} <= declares("CFBundleURLTypes", "CFBundleURLSchemes")
            or not (
                "html" in declares("CFBundleDocumentTypes", "CFBundleTypeExtensions")
                or "public.html" in declares("CFBundleDocumentTypes", "LSItemContentTypes")
            )
            or (frameworks / "Electron Framework.framework").exists()
        ):
            return
        for fw in frameworks.glob("* Framework.framework"):
            if (fw / "Resources/chrome_100_percent.pak").is_file() or (
                fw / "Resources/chrome_200_percent.pak"
            ).is_file():
                return "browser"
    except (OSError, ValueError, RuntimeError, TypeError, plistlib.InvalidFileException):
        return


def goals(mode):
    return ("navigate", "find", "read", "play") if mode == "browser" else ("navigate", "find")


def sample():
    return "Fairy" + secrets.token_hex(8).translate(str.maketrans("0123456789", "ghijklmnop"))


def _body(folder, goal, term):
    if goal == "find":
        return "<p>" + term + "</p>"
    if goal == "read":
        return f'<a href="story.html">{term}</a>'
    if goal == "play":
        with wave.open(str(folder / "silence.wav"), "wb") as stream:
            stream.setparams((1, 2, 8000, 0, "NONE", ""))
            stream.writeframes(bytes(16000 * 15))
        return (
            f'<h1>{term}</h1><audio id="a" muted src="silence.wav"></audio>'
            "<button onclick=\"a.play();this.textContent='Pause'\">Play</button>"
            '<span id="clock">00:00</span><script>a.ontimeupdate=()=>{clock.textContent='
            '"00:"+String(Math.floor(a.currentTime)).padStart(2,"0")}</script>'
        )
    return "<p>Local practice document</p>"


def prepare(folder, mode, goal, term):
    if (
        not re.fullmatch(r"Fairy[a-p]{16}", term)
        or mode not in ("browser", "editor")
        or goal not in goals(mode)
    ):
        fail(409, "unsafe_focus")
    work = folder / "profile"
    work.mkdir(mode=0o700)
    args = [
        "--user-data-dir=" + str(work),
        "--disable-extensions",
        "--new-window",
        "--force-renderer-accessibility",
    ]
    if mode == "browser":
        args += [
            "--use-mock-keychain",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-background-networking",
            "--disable-sync",
            "--disable-component-update",
            "--disable-default-apps",
            "--mute-audio",
        ]
        if goal == "read":
            (folder / "story.html").write_text(f"<h1>{term}</h1><p>Independent local reading sample.</p>")
    else:
        (work / "User").mkdir()
        (work / "User/settings.json").write_text(
            json.dumps(
                {
                    "workbench.startupEditor": "none",
                    "update.mode": "none",
                    "telemetry.telemetryLevel": "off",
                    "workbench.editor.enablePreview": False,
                    "workbench.tips.enabled": False,
                    "chat.disableAIFeatures": True,
                    "extensions.autoCheckUpdates": False,
                }
            )
        )
        args += [
            "--use-inmemory-secretstorage",
            "--extensions-dir=" + str(folder / "extensions"),
            "--disable-updates",
            "--skip-welcome",
            "--skip-release-notes",
        ]
    names = [sample() for _ in range(3)]
    index = secrets.choice([1, 2])
    if goal == "navigate":
        names[index] = term
    else:
        # Generalise the destination across examples. Its position and contents
        # vary, but its semantic label survives, just like a real library tab.
        names[index] = {"read": "Reading", "play": "Media", "find": "Collection"}[goal]
    for i, name in enumerate(names):
        body = _body(folder, goal, term) if i == index else "<p>Local practice</p>"
        if mode == "browser":
            path = folder / (name + ".html")
            path.write_text('<!doctype html><meta charset="utf-8"><title>' + name + "</title>" + body)
            args.append(path.as_uri())
        else:
            path = folder / name
            path.write_text(term if i == index and goal == "find" else "Local practice")
            args.append(str(path))
    return args, names


class ScopedSurface:
    """Restrict the live action space to the synthetic controls, including during repair."""

    def __init__(self, native, names, spec):
        self.native, self.names, self.spec = native, names, spec

    def observe(self):
        frame = self.native.observe()
        if not any(n["role"] == "tab" and n["name"] in self.names for n in frame["nodes"]):
            fail(409, "focus_mismatch")
        # Preserve the entire observation for gate and result checks. Only the
        # generated controls may compete for an action, even during repair.
        return {**frame, "nodes": [n if self.allowed(n) else dict(n, enabled=False) for n in frame["nodes"]]}

    def allowed(self, target):
        role, name = target["role"], target["name"]
        return (
            (role == "tab" and name in self.names)
            or (self.spec["goal"] == "read" and role == "link" and name == self.spec["subject"])
            or (self.spec["goal"] == "play" and role == "button" and name == "Play")
        )

    def perform(self, window, verb, target, query):
        if verb != "press" or query or not self.allowed(target):
            fail(409, "unsafe_focus")
        self.native.perform(window, verb, target, query)


def _verify_signature(path):
    try:
        result = subprocess.run(
            ["/usr/bin/codesign", "--verify", "-R=anchor apple generic", path],
            timeout=8, capture_output=True, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


@lru_cache(maxsize=32)
def _preview_signature(path, identity, minute):
    # Only discovery may reuse a recent result. Dispatch always verifies the bundle again.
    return _verify_signature(path)


def signature_ok(target, *, preview=False):
    path = target["bundle_path"]
    if not preview:
        return _verify_signature(path)
    identity = mac_bridge.bundle_identity(target)
    return bool(identity) and _preview_signature(path, tuple(identity), int(time.monotonic() // 60))


def occupied(target):
    try:
        exe = _executable(target)
        return bool(exe and running(exe))
    except (OSError, psutil.Error):
        return True


def running(exe):
    return any(p.info.get("exe") == str(exe) for p in psutil.process_iter(["exe"]))


@contextmanager
def workspace(service, target, spec, check, epoch):
    from .software_skills import Native

    mode = spec["lesson"]["profile"]
    if mode != profile(target):
        fail(409, "skill_unverified")
    exe = _executable(target)
    status = mac_bridge.MacBridge(service).status()
    if not status.get("practice_pid"):
        fail(409, "desktop_guard_required")
    if not status["accessibility_permission"]:
        fail(409, "accessibility_permission_required")
    if not exe or running(exe):
        fail(409, "desktop_busy")
    if not signature_ok(target):
        fail(409, "skill_unverified")
    with tempfile.TemporaryDirectory(prefix="fairy-study-") as tmp:
        folder = Path(tmp)
        args, names = prepare(folder, mode, spec["goal"], spec["subject"])

        def available():
            check()
            if live_priority.busy(service.db, include_load=True) or not home.desktop_idle():
                fail(409, "desktop_interrupted")

        available()
        if running(exe) or exe != _executable(target):
            fail(409, "desktop_busy")
        child = subprocess.Popen(
            [str(exe), *args],
            cwd=tmp,
            env={"PATH": os.defpath, "HOME": tmp, "TMPDIR": tmp},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:

            def bound():
                available()
                if child.poll() is not None:
                    fail(409, "focus_mismatch")

            native = Native(target, spec["subject"], bound)
            native.base["expectedPID"] = child.pid
            time.sleep(3.5 if mode == "browser" else 5)
            bound()
            yield ScopedSurface(native, names, spec)
        finally:
            if child.poll() is None:
                child.terminate()
                child.wait(timeout=8)
