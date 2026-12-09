"""Read the descriptive fields of the owner's confirmed, single-line persona format."""

import os
from pathlib import Path
import re


def _description(value):
    value = value.partition(" #")[0].strip()
    if value.startswith(('"', "'")) and value.endswith(value[0]):
        value = value[1:-1]
    if (not value or len(value) > 180 or value.startswith(("!", "&", "*", "|", ">", "{", "["))
            or not value.isprintable()):
        return ""
    return value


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
    if any(seeds):
        profile["seeds"] = [item for item in seeds if item][:3]
    if any(avoid):
        profile["avoid"] = [item for item in avoid if item][:6]
    return profile if statuses == ["confirmed"] else {}
