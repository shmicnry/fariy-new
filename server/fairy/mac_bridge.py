"""Realpath-confined Mac bridge with read-only probes and explicit write scopes."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import plistlib
import re
import secrets
import subprocess
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .bridge_process import WECHAT_PROTOCOL, run_bridge
from .document_extract import mac_bridge_helper
from .mac_file_shares import walk
from .service import fail

PLANNED_EXTENSIONS = (".txt", ".md", ".csv", ".json")


APP_ROOTS = (Path("/Applications"), Path("/System/Applications"), Path("/System/Applications/Utilities"),
             Path.home() / "Applications")


# Current and legacy bridge bundles are implementation details, never desktop targets.
_BRIDGES = {"io.fairy.life.desktop", "io.fairy.host.desktop", "io.fairy.desktopbridge"}


def _catalog(root):
    """Include vendor folders, never follow links or enter another app bundle."""
    for entry in sorted(root.iterdir(), key=lambda path: path.name.casefold()):
        if entry.name.startswith(".") or entry.is_symlink():
            continue
        if entry.suffix == ".app":
            yield entry
        elif entry.suffix.lower() not in {".bundle", ".framework", ".plugin", ".app"} and entry not in APP_ROOTS and entry.is_dir():
            try:
                yield from sorted(entry.glob("*.app"), key=lambda path: path.name.casefold())
            except OSError:
                continue


def installed_apps():
    """Unambiguous GUI bundles only. Never interpret input as a path or command."""
    apps = {}
    for root in APP_ROOTS:
        try:
            if root.resolve(strict=True) != root:
                continue
            entries = list(_catalog(root))
        except (OSError, RuntimeError):
            continue
        for app in entries:
            if app.name.startswith(".") or app.is_symlink() or app.suffix != ".app" or not app.stem.isprintable() or not 1 <= len(app.stem) <= 90:
                continue
            try:
                info = app/"Contents"/"Info.plist"
                if info.resolve(strict=True) != info or not info.is_file() or info.stat().st_size > 2**20:
                    continue
                with info.open("rb") as file:
                    data = plistlib.load(file)
                bundle = data.get("CFBundleIdentifier") if isinstance(data, dict) else None
                if (not isinstance(bundle,str) or not re.fullmatch(r"[A-Za-z0-9_-]+(?:[.][A-Za-z0-9_-]+)+",bundle)
                        or data.get("CFBundlePackageType") != "APPL" or data.get("LSBackgroundOnly")
                        or bundle.casefold() in _BRIDGES
                        or data.get("CFBundleExecutable") == "FairyMacBridge"):
                    continue
            except (OSError, RuntimeError, ValueError, plistlib.InvalidFileException):
                continue
            key = app.stem.replace(" ", "").casefold()
            apps[key] = None if key in apps else dict(name=app.stem, bundle_path=str(app), bundle_id=bundle)
    return [a for a in apps.values() if a]


def bundle_identity(app):
    try:
        metadata = Path(app["bundle_path"]).stat()
        return [app["bundle_id"], metadata.st_dev, metadata.st_ino, metadata.st_mtime_ns]
    except OSError:
        return None


def launch_identity(name):
    """Always rediscover the app before an action, even when planning had a snapshot."""
    return next((bundle_identity(app) for app in installed_apps() if app["name"] == name), None)


def application_catalog(config):
    """Resolve grants against the entire inventory, before role or skill filtering."""
    allowed = set(config.get("mac_allowed_apps", []))
    all_installed = bool(config.get("mac_execute") and config.get("mac_installed_apps"))
    apps = installed_apps()
    ids = Counter(a["bundle_id"].casefold() for a in apps)
    names = {a["name"].casefold() for a in apps}

    def eligible(app):
        bundle, name = app["bundle_id"], app["name"]
        return (all_installed or app["bundle_path"] in allowed
                or (name in allowed and name.casefold() not in ids)
                or (bundle in allowed and bundle.casefold() not in names and ids[bundle.casefold()] == 1))

    return [dict(app, allowed=eligible(app)) for app in apps]


def application_grants(config):
    grants = list(config.get("mac_allowed_apps", []))
    if config.get("mac_execute") and config.get("mac_installed_apps"):
        from .home_desktop import _APPLICATIONS
        for app in installed_apps():
            if app["bundle_id"] == _APPLICATIONS.get(app["name"],app["bundle_id"]):
                grants.append(app["bundle_path"])
    return grants


def chrome_allowed(service, session, prefs):
    from .store import view
    config = next((view(r) for r in service.rows(session, "config") if r.status == "active"), {})
    return bool(prefs.desktop_enabled and config.get("mac_execute") and
                {"Google Chrome", "com.google.Chrome", "谷歌浏览器", "/Applications/Google Chrome.app"}.intersection(
                    application_grants(config)))


class MacBridge:
    def __init__(self, service):
        self.service = service

    def require_desktop(self, expected=None):
        from .desktop_control import require_available

        if self.service is not None:
            with self.service.db.sessions() as s:
                if host_guard := getattr(self.service.db, "guard_host", None):
                    host_guard(s)
                return require_available(s, expected)

    def _config(self):
        with self.service.db.sessions() as session:
            configs = [
                row
                for row in self.service.rows(session, "config")
                if row.status == "active"
            ]
            if not configs:
                return {
                    "mac_allowed_apps": [],
                    "mac_allowed_paths": [],
                    "mac_execute": False,
                    "mac_file_write": False,
                }
            return json.loads(configs[0].payload)

    @staticmethod
    def _sw_vers():
        try:
            product = subprocess.run(
                ["/usr/bin/sw_vers", "-productVersion"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            ).stdout.strip()
            build = subprocess.run(
                ["/usr/bin/sw_vers", "-buildVersion"],
                capture_output=True,
                text=True,
                timeout=2,
                check=False,
            ).stdout.strip()
            return product, build
        except (OSError, subprocess.TimeoutExpired):
            return None, None

    @staticmethod
    def _helper_status():
        try:
            process = run_bridge(mac_bridge_helper(), "status", timeout=4)
            if process.returncode != 0:
                return None
            payload = json.loads(process.stdout)
            if payload.get("bridge") != "fairy-mac-bridge":
                return None
            return payload
        except (OSError, subprocess.TimeoutExpired, ValueError, TypeError):
            return None

    def status(self):
        config = self._config()
        version, build = self._sw_vers()
        helper = self._helper_status()
        tcc = helper.get("tcc", {}) if helper else {}
        native_chat = bool(helper and helper.get("wechat_protocol") == WECHAT_PROTOCOL)
        return {
            "platform": sys_platform(),
            "machine": platform.machine(),
            "release": platform.release(),
            "macos_version": version,
            "macos_build": build,
            "executor_mode": (
                "scoped_actions"
                if config.get("mac_execute") or config.get("mac_file_write")
                else "observe_only"
            ),
            "configured_app_count": (len(installed_apps()) if config.get("mac_execute") and config.get("mac_installed_apps")
                                     else len(config.get("mac_allowed_apps", []))),
            "configured_path_count": len(config.get("mac_allowed_paths", [])),
            "accessibility_permission": (
                tcc.get("accessibility", "unknown_not_probed")
                if tcc
                else "unknown_not_probed"
            ),
            "screen_recording_permission": (
                tcc.get("screen_recording", "unknown_not_probed")
                if tcc
                else "unknown_not_probed"
            ),
            "helper_version": helper.get("version") if helper else None,
            # Capabilities of the separate Home command. Live authorization and
            # the foreground target are checked again for every action.
            "home_actions": bool(helper and helper.get("home_actions") is True),
            "desktop_live": bool(helper and helper.get("desktop_live") is True),
            "desktop_guard": bool(helper and helper.get("desktop_guard") is True),
            "desktop_vision": bool(helper and helper.get("desktop_vision") is True),
            "desktop_prepare": bool(helper and helper.get("desktop_prepare") is True),
            "practice_pid": bool(helper and helper.get("practice_pid") is True),
            "practice_seal": bool(helper and helper.get("practice_seal") is True),
            "desktop_practice": bool(helper and helper.get("desktop_practice") is True),
            "home_window_ocr": bool(helper and helper.get("home_window_ocr") is True),
            "wechat_read": native_chat and helper.get("wechat_read") is True,
            "wechat_send": native_chat and helper.get("wechat_send") is True,
            "feed_evidence": bool(helper and helper.get("feed_evidence") is True),
            "quicktime_control": bool(helper and helper.get("quicktime_control") is True),
            "arbitrary_shell": False,
            "input_injection": False,
            "screen_capture": False,
            "execute_action_available": bool(
                config.get("mac_execute") and (config.get("mac_allowed_apps") or config.get("mac_installed_apps"))
            ),
            "file_create_action_available": bool(
                config.get("mac_file_write") and config.get("mac_allowed_paths")
            ),
        }

    def applications(self):
        config = self._config()
        apps = application_catalog(config)
        count = len(set(config.get("mac_allowed_apps", [])))
        return {"applications": apps, "allowlist_count": count,
                "launch_available": bool(config.get("mac_execute") and (count or config.get("mac_installed_apps")))}

    def open_app(self, name, *, desktop_revision=None, document=None, expected_identity=None):
        revision = self.require_desktop(desktop_revision)
        config = self._config()
        if not config.get("mac_execute"):
            fail(409, "mac_execute_not_enabled")
        allowed = set(config.get("mac_allowed_apps", []))
        # Resolve only the scanned bundle. Never let Launch Services choose
        # an unobserved copy for a missing, ambiguous or stale identifier.
        candidates = [app for app in self.applications()["applications"]
                      if name == app["name"] or (name in allowed and name == app.get("bundle_id"))]
        if len(candidates) != 1 or not candidates[0]["allowed"]:
            fail(403, "application_outside_allowlist")
        target = candidates[0]["bundle_path"]
        self.require_desktop(revision)
        if self._config() != config:
            fail(409, "home_preferences_changed")
        args = ["/usr/bin/open", "-a", target]
        if document is not None:
            document.check()
            args.append(str(document.path))
        if expected_identity is not None and bundle_identity(candidates[0]) != expected_identity:
            fail(409, "home_preferences_changed")
        try:
            process = subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
                env={"PATH": os.defpath},
            )
        except (OSError, subprocess.TimeoutExpired):
            fail(503, "application_launch_failed")
        if process.returncode != 0:
            fail(503, "application_launch_failed")
        return {
            "application": name,
            "command_result": "success",
            "verification": "launch_command_succeeded_window_not_verified",
        }

    def files(self, requested):
        if not requested:
            fail(422, "path_required")
        roots = []
        for raw in self._config().get("mac_allowed_paths", []):
            try:
                roots.append(Path(raw).resolve(strict=True))
            except (OSError, RuntimeError):
                continue
        if not roots:
            fail(409, "no_allowlisted_paths")
        try:
            target = Path(requested).resolve(strict=True)
        except (OSError, RuntimeError):
            fail(404, "path_not_found")
        allowed = any(target == root or target.is_relative_to(root) for root in roots)
        if not allowed:
            fail(403, "path_outside_allowlist")
        if not target.is_dir():
            fail(422, "directory_required")
        entries = []
        try:
            children = sorted(target.iterdir(), key=lambda path: path.name.casefold())
        except OSError:
            fail(403, "directory_not_readable")
        for child in children[:100]:
            try:
                resolved = child.resolve(strict=False)
                contained = any(
                    resolved == root or resolved.is_relative_to(root) for root in roots
                )
                stat = child.stat(follow_symlinks=False)
                entries.append(
                    {
                        "name": child.name,
                        "kind": (
                            "directory"
                            if child.is_dir()
                            else "file" if child.is_file() else "other"
                        ),
                        "bytes": stat.st_size,
                        "modified_at": datetime.fromtimestamp(
                            stat.st_mtime, timezone.utc
                        ).isoformat(),
                        "contained": contained,
                        "symlink": child.is_symlink(),
                    }
                )
            except OSError:
                continue
        return {
            "path": str(target),
            "entries": entries,
            "truncated": len(children) > 100,
            "read_only": True,
        }

    def create_file(self, requested, content, *, filename=""):
        config = self._config()
        if not config.get("mac_file_write"):
            fail(409, "mac_file_write_not_enabled")
        if not requested and Path(filename).suffix.lower() not in PLANNED_EXTENSIONS:
            fail(422, "path_required")
        if not isinstance(content, str) or not content:
            fail(422, "file_content_required")
        payload = content.encode("utf-8")
        if len(payload) > 256 * 1024:
            fail(413, "file_content_too_large")
        roots = []
        for raw in config.get("mac_allowed_paths", []):
            try:
                roots.append(Path(raw).resolve(strict=True))
            except (OSError, RuntimeError):
                continue
        if not roots:
            fail(409, "no_allowlisted_paths")
        if requested:
            target = Path(requested)
            if not target.is_absolute() or target.name in ("", ".", ".."):
                fail(422, "file_path_must_be_absolute")
        else:
            from .file_plan import destination

            try:
                target = destination(filename, allowed_roots=roots)
            except PermissionError:
                fail(403, "path_outside_allowlist")
            except (ValueError, OSError, RuntimeError):
                fail(422, "invalid_file_destination")
        try:
            parent = target.parent.resolve(strict=True)
        except (OSError, RuntimeError):
            fail(404, "parent_directory_not_found")
        resolved = parent / target.name
        if not any(
            resolved == root or resolved.is_relative_to(root)
            for root in roots
        ):
            fail(403, "path_outside_allowlist")
        if resolved.exists() or target.is_symlink():
            fail(409, "file_already_exists")

        try:
            with walk(parent.anchor, parent.parts[1:]) as directory:
                directory_fd = os.dup(directory)
        except OSError:
            fail(403, "parent_directory_not_writable")

        from .mobile_files import _same_file, publish_upload

        # Verify a private sibling first. A failed write never owns the requested name.
        staged = ".fairy-" + secrets.token_hex(16)
        try:
            try:
                fd = os.open(staged, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600,
                             dir_fd=directory_fd)
            except OSError:
                fail(403, "file_not_writable")
            try:
                with os.fdopen(fd, "w+b", closefd=False) as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(fd)
                    original = os.fstat(fd)
                    handle.seek(0)
                    written = handle.read(len(payload) + 1)
                digest = hashlib.sha256(written).hexdigest()
                if written != payload or digest != hashlib.sha256(payload).hexdigest():
                    fail(503, "file_verification_failed")
                _same_file(directory_fd, staged, original)
                publish_upload(directory_fd, staged, target.name)
                _same_file(directory_fd, target.name, original)
            except FileExistsError:
                fail(409, "file_already_exists")
            except OSError:
                fail(503, "file_write_failed")
            finally:
                try:
                    current = os.stat(staged, dir_fd=directory_fd, follow_symlinks=False)
                    if os.path.samestat(current, os.fstat(fd)):
                        os.unlink(staged, dir_fd=directory_fd)
                except OSError:
                    pass
                finally:
                    os.close(fd)
        finally:
            os.close(directory_fd)
        return {
            "path": str(resolved),
            "bytes": len(written),
            "sha256": digest,
            "overwrote": False,
            "verification": "hash_and_byte_readback_matched",
        }

    def ax_tree(self, bundle_id=None, *, desktop_revision=None):
        revision = self.require_desktop(desktop_revision)
        helper = self._helper_status()
        if helper is None:
            fail(503, "mac_bridge_helper_unavailable")
        if not bundle_id:
            # Pin auto-selection before launching the next process. A focus change
            # must never cause a general-purpose skill to inspect a private chat.
            bundle_id = next(
                (a.get("bundle_id") for a in helper.get("applications", []) if a.get("active")),
                None,
            )
            if not bundle_id:
                fail(409, "application_not_running")
        if bundle_id.casefold() == "com.tencent.xinwechat":
            fail(403, "wechat_scope_required")
        args = ["ax-tree"]
        if bundle_id:
            args.append(bundle_id)
        self.require_desktop(revision)
        try:
            process = run_bridge(mac_bridge_helper(), *args, timeout=8)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            fail(503, "mac_ax_tree_failed")
        if process.returncode != 0:
            if "accessibility_permission_required" in process.stderr:
                fail(403, "accessibility_permission_required")
            fail(503, "mac_ax_tree_failed")
        try:
            payload = json.loads(process.stdout)
        except (ValueError, TypeError):
            fail(503, "mac_ax_tree_invalid_output")
        if not isinstance(payload, dict) or not isinstance(payload.get("nodes"), list):
            fail(503, "mac_ax_tree_invalid_output")
        return dict(payload, read_only=True, input_injection=False)


def sys_platform():
    return os.uname().sysname if hasattr(os, "uname") else platform.system()
