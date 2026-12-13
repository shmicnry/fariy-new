"""Read the descriptive fields of the owner's confirmed, single-line persona format."""

import json
import os
from pathlib import Path
import re
import stat
import unicodedata


def is_assistant_name(name: str, *, spoken=False) -> bool:
    """Match an explicit address without adding private aliases to the model context."""
    def normalized(value):
        return unicodedata.normalize("NFKC", value).strip().casefold()

    name = normalized(name)
    if name == "fairy":
        return True
    root = os.getenv("FAIRY_DATA_ROOT")
    if not root or not re.fullmatch(r"[\w-]{1,32}", name):
        return False
    if name == normalized(read_persona().get("name", "")):
        return True
    return _matches_alias(root, name, "aliases.json") or (
        spoken and _matches_alias(root, name, "voice-aliases.json")
    )


def _matches_alias(root, name, filename):
    # An optional, bounded JSON array stored alongside the owner's identity.
    try:
        directory = os.open(Path(root) / "identity", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 4096:
                return False
            aliases = json.loads(stream.read(4097))
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(aliases, list) or len(aliases) > 32 or not all(isinstance(a, str) for a in aliases):
        return False
    return any(name == unicodedata.normalize("NFKC", alias).strip().casefold() for alias in aliases)


def _description(value):
    value = value.partition(" #")[0].strip()
    if value.startswith(('"', "'")) and value.endswith(value[0]):
        value = value[1:-1]
    if (not value or len(value) > 180 or value.startswith(("!", "&", "*", "|", ">", "{", "["))
            or not value.isprintable()):
        return ""
    return value


def _original_dialogue(folder):
    path = folder / "dialogue-profile.json"
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        with path.open("rb") as stream:
            raw = stream.read(8193)
        if len(raw) > 8192:
            return {}
        record = json.loads(raw)
    except (OSError, ValueError, RecursionError):
        return {}
    if not isinstance(record, dict) or record.get("format") != 1:
        return {}
    checksum = record.get("source_sha256")
    fields = record.get("expression")
    if (record.get("source") != "orchestrator/code/persona_profile.py"
            or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
            or not isinstance(fields, dict)):
        return {}
    output = {}
    for key in ("temperament", "music_taste", "conversation_style", "work_style"):
        value = fields.get(key)
        if isinstance(value, str) and 0 < len(value) <= 800 and value.isprintable():
            output[key] = value
    return output


def read_persona():
    root = os.getenv("FAIRY_DATA_ROOT")
    if not root:
        return {}
    folder = Path(root) / "identity"
    path = folder / "persona.yaml"
    try:
        if folder.is_symlink() or path.is_symlink() or not path.is_file():
            return {}
        with path.open("rb") as file:
            data = file.read(16385)
        if len(data) > 16384:
            return {}
        lines = data.decode("utf-8-sig").splitlines()
    except (OSError, UnicodeError):
        return {}

    # The original profile uses a flat root with single-line descriptions. Never ingest
    # adjacent Markdown, paths, arbitrary YAML, or configuration affecting capabilities.
    profile = {}
    seeds = []
    avoid = []
    boundaries = []
    section = seed = style_key = ""
    statuses = []
    started = False
    for line in lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line == "---":
            if started:
                return {}
            started = True
            continue
        if line == "...":
            break
        started = True
        heading = re.fullmatch(r"([^ \t:][^:]*):(?: +(.*))?", line)
        if heading:
            section = heading[1]
            seed = style_key = ""
            if section == "status":
                statuses.append(_description(heading[2] or ""))
            continue
        if not line.startswith(" "):
            section = seed = style_key = ""
            continue
        field = re.fullmatch(r"  ([a-z_]+):(?: +(.*))?", line)
        if field:
            key, value = field[1], _description(field[2] or "")
            if section == "identity" and key in ("name", "relationship", "pronouns") and value:
                profile[key] = value
            elif section == "style":
                style_key = key
                if key in ("tone", "sentence", "humor") and value:
                    profile[key] = value
                elif key == "avoid":
                    raw = (field[2] or "").strip()
                    if raw.startswith("[") and raw.endswith("]"):
                        avoid.extend(_description(item) for item in raw[1:-1].split(","))
                    elif value:
                        avoid.append(value)
            elif section == "toggles" and key in ("roleplay", "embodiment_metaphor") and value in ("true", "false"):
                profile[key] = value == "true"
        elif section == "boundaries" and line.startswith("  - "):
            if value := _description(line.removeprefix("  - ")):
                boundaries.append(value)
        elif section == "seeds":
            seed_id = re.fullmatch(r"  - id: +(.+)", line)
            if seed_id:
                seed = _description(seed_id[1])
            elif re.fullmatch(r"  -.*", line):
                seed = ""
            elif seed in ("honesty", "curiosity", "presence") and line.startswith("    text: "):
                seeds.append(_description(line.removeprefix("    text: ")))
                seed = ""
        elif section == "style" and style_key == "avoid":
            item = re.fullmatch(r" {4,6}- +(.+)", line)
            if item:
                avoid.append(_description(item[1]))
    if boundaries:
        profile["boundaries"] = boundaries[:8]
    if any(seeds):
        profile["seeds"] = [item for item in seeds if item][:3]
    if any(avoid):
        profile["avoid"] = [item for item in avoid if item][:6]
    if statuses != ["confirmed"]:
        return {}
    profile.update(_original_dialogue(folder))
    return profile
