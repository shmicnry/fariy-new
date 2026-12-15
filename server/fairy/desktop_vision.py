"""Small fixed vocabulary from the local window recognizer, never OCR text."""
from .service import fail


_REGIONS = {"top": "上部", "middle": "中部", "bottom": "下部"}
_CONTROLS = {
    "play": "播放", "pause": "暂停", "next": "下一条", "previous": "上一条",
    "board": "64 个棋盘格", "start": "开始", "resume": "继续", "keypad": "数字键", "equals": "等号", "clear": "清除",
}
_DENSITY = {"none": "未识别到文字", "sparse": "文字较少", "moderate": "文字适中", "dense": "文字较多"}
_PLAYBACK = {"unknown": "", "playing_hint": "可能正在播放", "paused_hint": "可能已暂停"}
_GAME = {"unknown": "", "won": "出现胜利提示", "lost": "出现失败提示", "over": "出现结束提示"}
_APP_CONTROLS = {
    "douyin": ("play", "pause", "next", "previous"),
    "game": ("start", "resume", "board"),
    "desktop": ("keypad", "equals", "clear"),
}


def _subset(items, options):
    return isinstance(items, list) and len(items) <= len(options) and items == [k for k in options if k in items]


def validate(state, activity):
    if (not isinstance(state, dict)
            or state.keys() != {"regions", "controls", "playback", "game", "text_density"}
            or not _subset(state["regions"], _REGIONS) or not _subset(state["controls"], _APP_CONTROLS[activity])
            or activity == "desktop" and (state["regions"] or not state["controls"])
            or state["text_density"] not in tuple(_DENSITY)
            or (state["text_density"] == "none") != (not state["regions"])
            or "pause" in state["controls"] and "play" in state["controls"]
            or state["game"] not in tuple(_GAME) or state["playback"] not in tuple(_PLAYBACK)
            or state["game"] != "unknown" and activity != "game"
            or state["playback"] != "unknown" and activity != "douyin"
            or (state["playback"] == "playing_hint") != ("pause" in state["controls"])
            or (state["playback"] == "paused_hint") != ("play" in state["controls"])):
        fail(503, "mac_home_invalid_output")
    return state


def summary(state, samples, stable):
    # A transient reading is never promoted to a confirmed playback result.
    regions = "、".join(_REGIONS[key] for key in state["regions"])
    controls = "、".join(_CONTROLS[key] for key in state["controls"])
    density = ("仅核对计算器按钮" if any(k in _APP_CONTROLS["desktop"] for k in state["controls"])
               else _DENSITY[state["text_density"]])
    parts = [density, "文字分布在" + regions if regions else "",
             "可见控件包括" + controls if controls else ""]
    if stable:
        parts.extend((_PLAYBACK[state["playback"]], _GAME[state["game"]]))
    else:
        parts.append("画面尚未稳定")
    return {"summary": "，".join(part for part in parts if part) + "。", "samples": samples, "stable": stable}
