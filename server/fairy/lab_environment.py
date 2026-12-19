"""Bounded discovery. A local app may supply a copy, never a host execution path."""
import os
import plistlib
import stat
import subprocess
from hashlib import sha256
from pathlib import Path

from . import lab_course as course

ROOT = Path("/Applications")
LIMIT = 1024**3
# Public document type declarations are hypotheses. Confirm them in the guest.
TYPES = dict(txt="public.plain-text", rtf="public.rtf", pdf="com.adobe.pdf",
             csv="public.comma-separated-values-text", html="public.html",
             md="net.daringfireball.markdown", png="public.png", jpg="public.jpeg")


def declared(info):
    formats = set()
    for doc in info.get("CFBundleDocumentTypes", []):
        if not isinstance(doc, dict) or doc.get("CFBundleTypeRole") not in ("Editor", "Viewer"):
            continue
        identifiers = doc.get("LSItemContentTypes", [])
        extensions = doc.get("CFBundleTypeExtensions", [])
        if not isinstance(identifiers, list) or not isinstance(extensions, list):
            continue
        formats.update(k for k, uti in TYPES.items() if uti in identifiers or k in extensions)
    return [fmt for fmt in course.FORMATS if fmt in formats]


def enabled():
    return os.getenv("FAIRY_LAB_MIRROR") == "signed-documents"


def candidate(app):
    from .software_skills import DENIED

    key = app["bundle_id"].casefold()
    path = Path(app["bundle_path"])
    if (not enabled() or path.parent != ROOT or path.suffix != ".app" or key in DENIED
            or key.startswith(("io.fairy.", "com.apple."))):
        return
    try:
        metadata = path / "Contents/Info.plist"
        if (metadata.resolve(strict=True) != metadata or not metadata.is_file()
                or metadata.stat().st_size > 2**20 or (path / "Contents/_MASReceipt").exists()):
            return
        raw = metadata.read_bytes()
        info = plistlib.loads(raw)
        if info["CFBundleIdentifier"] != app["bundle_id"] or info["CFBundlePackageType"] != "APPL":
            return
        formats = declared(info)
        if formats:
            return dict(types=formats, version="local-" + sha256(raw).hexdigest()[:48], mirror=True)
    except (OSError, KeyError, TypeError, ValueError, RuntimeError, plistlib.InvalidFileException):
        return


def include(entries, apps):
    if not enabled() or not entries:
        return entries
    result = dict(entries)
    baseline = next(iter(entries.values())).get("baseline")
    if baseline:
        for app in apps:
            if app["bundle_id"] not in result and (spec := candidate(app)):
                result[app["bundle_id"]] = dict(spec, baseline=baseline)
    return result


def origin(job):
    from . import mac_bridge

    matches = [a for a in mac_bridge.installed_apps()
               if a["bundle_id"] == job["app"] and mac_bridge.bundle_identity(a) == job["identity"][0]]
    if len(matches) != 1 or not enabled():
        raise course.Stopped("guard")
    spec = candidate(matches[0])
    if not spec or spec["version"] != job["identity"][1] or job["format"] not in spec["types"]:
        raise course.Stopped("source")
    return matches[0]


def validate(path):
    # Only notarization-eligible Developer ID applications. No unsigned or local development builds.
    req = "anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"
    for cmd in (["/usr/bin/codesign", "--verify", "--strict", "--deep", "-R=" + req],
                ["/usr/sbin/spctl", "--assess", "--type", "execute"]):
        if subprocess.run([*cmd, str(path)], timeout=15, capture_output=True).returncode:
            raise course.Stopped("source")


def internal_link(entry, rel):
    # Preserve the signed spelling. Parent steps may only precede ordinary
    # components and must stay within Contents, even before links are resolved.
    raw = os.readlink(entry)
    link = Path(raw)
    if (link.is_absolute() or not link.parts or rel.parts[0] != "Contents"
            or len(rel.parts) < 3 or len(link.parts) > 64):
        raise course.Stopped("source")
    depth = len(rel.parent.parts) - 1
    descending = False
    for part in link.parts:
        if part == "..":
            depth -= 1
            if descending or depth < 0:
                raise course.Stopped("source")
        else:
            descending = True
    if not descending:
        raise course.Stopped("source")
    return raw


def copy_bundle(src, dest, guard):
    # No path traversal, devices, extended attributes, profiles or installer steps.
    links = []
    total = count = 0
    dest.mkdir(mode=0o700)
    for entry in src.rglob("*"):
        count += 1
        if count > 20000:
            raise course.Stopped("source")
        if count % 128 == 1:
            guard()
        rel = entry.relative_to(src)
        mode = entry.lstat().st_mode
        target = dest / rel
        if stat.S_ISLNK(mode):
            links.append((target, internal_link(entry, rel)))
            continue
        if rel.parts[0] != "Contents" or entry.resolve(strict=True) != entry:
            raise course.Stopped("source")
        if stat.S_ISDIR(mode):
            target.mkdir(mode=0o700)
            continue
        if not stat.S_ISREG(mode):
            raise course.Stopped("source")
        with os.fdopen(os.open(entry, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            st = os.fstat(f.fileno())
            if st.st_nlink != 1 or not stat.S_ISREG(st.st_mode):
                raise course.Stopped("source")
            with target.open("xb") as out:
                while chunk := f.read(1024 * 1024):
                    total += len(chunk)
                    if total > LIMIT:
                        raise course.Stopped("source")
                    if total // (32 * 1024**2) != (total - len(chunk)) // (32 * 1024**2):
                        guard()
                    out.write(chunk)
            target.chmod(0o700 if mode & 0o111 else 0o600)
    # Publish links only after all bytes have been copied. No write follows a link.
    for target, link in links:
        target.symlink_to(link)
    for target, _ in links:
        try:
            resolved = target.resolve(strict=True)
            if not resolved.is_relative_to(dest / "Contents") or resolved in target.parents:
                raise course.Stopped("source")
        except (RuntimeError, OSError):
            raise course.Stopped("source") from None


def stage(folder, job, guard):
    import json

    source = Path(origin(job)["bundle_path"])
    target = folder / "Kit/Document.app"
    validate(source)
    guard()
    copy_bundle(source, target, guard)
    validate(target)
    guard()
    origin(job)
    digest = sha256((target / "Contents/Info.plist").read_bytes()).hexdigest()
    if job["identity"][1] != "local-" + digest[:48]:
        raise course.Stopped("source")
    with (folder / "Lessons/mirror.json").open("x") as f:
        json.dump({"bundle":job["app"], "digest":digest}, f)
    return digest


def explain(item, entry, stop=None):
    if stop:
        return "waiting", course.REASONS[stop["reason"]]
    if item["state"] == "ready":
        return "profile", "使用主机临时资料，练习后清理"
    if entry:
        if entry.get("mirror"):
            return "mirror", "先复核已签名的应用副本，再在离线环境检查声明的格式"
        if entry.get("package"):
            return "package", "仅向隔离副本提供已核验的安装包"
        return "guest", "在已登记镜像上换样练习，按结果复验"
    if item["state"] == "blocked":
        return "waiting", item["detail"]
    return "unavailable", "没有符合授权、应用签名和课程条件的环境，暂不启动"
