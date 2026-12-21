"""Infer distinct applications from declared document roles. Never read a user's files."""
from functools import lru_cache
from pathlib import Path
import plistlib
import re

ROLE = r"\.[A-Za-z0-9][A-Za-z0-9_+-]{0,15}\s*(?:查看器|编辑器)"
_SYSTEM_TYPES = Path("/System/Library/CoreServices/CoreTypes.bundle/Contents/Info.plist")


def _strings(values):
    if isinstance(values, str):
        values = [values]
    return (v.lower() for v in values if isinstance(v, str)) if isinstance(values, list) else ()


@lru_cache(maxsize=1)
def _system_extensions():
    # Read the OS document type registry, never infer support from the app's brand.
    try:
        data = plistlib.loads(_SYSTEM_TYPES.read_bytes())
        return {item["UTTypeIdentifier"]: frozenset(_strings(
                    item.get("UTTypeTagSpecification", {}).get("public.filename-extension")))
                for item in data.get("UTExportedTypeDeclarations", []) if "UTTypeIdentifier" in item}
    except (OSError, TypeError, ValueError, AttributeError, plistlib.InvalidFileException):
        return {}


def declarations(app):
    info = Path(app["bundle_path"]) / "Contents/Info.plist"
    try:
        if info.resolve(strict=True) != info or not info.is_file() or info.stat().st_size > 2**20:
            return set()
        data = plistlib.loads(info.read_bytes())
        if not isinstance(data, dict) or data.get("CFBundleIdentifier") != app["bundle_id"]:
            return set()
        types = data.get("CFBundleDocumentTypes")
        if not isinstance(types, list):
            return set()
        result = set()
        for entry in types:
            if not isinstance(entry, dict) or entry.get("CFBundleTypeRole") not in ("Viewer", "Editor"):
                continue
            if entry.get("LSHandlerRank") == "None":
                continue
            role = "查看器" if entry["CFBundleTypeRole"] == "Viewer" else "编辑器"
            extensions = set(_strings(entry.get("CFBundleTypeExtensions")))
            for uti in _strings(entry.get("LSItemContentTypes")):
                extensions.update(_system_extensions().get(uti, ()))
            result.update("." + ext + role for ext in extensions if re.fullmatch(ROLE, "." + ext + role))
        return result
    except (OSError, RuntimeError, TypeError, ValueError, plistlib.InvalidFileException):
        return set()


MAX_TARGETS = 4


def assign(apps, roles, preferred=(), *, eligible=()):
    """Return only a unique assignment. Search scarce roles first, not installation order."""
    matches = assignments(apps, roles, preferred, eligible=eligible)
    first = next(matches, [])
    return first if next(matches, None) is None else []


def assignments(apps, roles, preferred=(), *, eligible=()):
    if not 1 <= len(roles) <= MAX_TARGETS or any(
            slots and len(slots) != len(roles) for slots in (preferred, eligible)):
        return []
    from .software_engine import norm
    pool = [(app, declarations(app)) for app in apps]
    choices = []
    for i, selector in enumerate(roles):
        if re.fullmatch(ROLE, selector):
            candidates = [a for a, supported in pool if selector in supported]
            if eligible and eligible[i]:
                candidates = [a for a in candidates if a["name"] in eligible[i]]
        else:
            # Explicit slots reserve their bundle even if it also handles
            # another requested role. Never resolve a name collision by history.
            candidates = [a for a in apps if norm(a["name"]) == norm(selector)]
            if len(candidates) != 1:
                return []
        choices.append([a for a in candidates if not preferred or preferred[i] == a["name"]])
    order = sorted(range(len(roles)), key=lambda i: len(choices[i]))
    names = [None] * len(roles)

    def solve(depth, used):
        if depth == len(order):
            yield names.copy()
            return
        i = order[depth]
        for app in choices[i]:
            bundle = app["bundle_id"].casefold()
            if bundle not in used:
                names[i] = app["name"]
                yield from solve(depth + 1, used | {bundle})

    yield from solve(0, set())
