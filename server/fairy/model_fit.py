"""Read-only sizing for the server running Fairy, never the phone or a remote Ollama."""
import json
import os
import re
import subprocess
import threading

_SLOT = threading.BoundedSemaphore(1)


def recommend():
    path = os.environ.get("FAIRY_LLMFIT", "")
    if not os.path.isabs(path):
        return "后端未配置 llmfit。需要在运行 Fairy 的机器上指定 FAIRY_LLMFIT 的绝对路径。"
    if not _SLOT.acquire(blocking=False):
        return "正在检测这台后端的硬件，请稍后再试。"
    try:
        raw = subprocess.check_output(
            [path, "recommend", "--force-runtime", "llamacpp", "--max-context", "4096",
             "--min-fit", "good", "--use-case", "chat", "-n", "500"], stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=12, env={"PATH": os.defpath, "LANG": "C", "HOME": os.path.expanduser("~")},
        )
        lines = []
        candidates = json.loads(raw)["models"]
        # Prefer official Chinese chat checkpoints over domain-specific forks.
        candidates.sort(key=lambda m: not re.fullmatch(r"Qwen/Qwen[0-9.]+-[0-9.]+B-(Instruct|Chat)", m["name"]))
        for model in candidates:
            name, quant = model["name"], model["best_quant"]
            ram, speed = model["memory_required_gb"], model["estimated_tps"]
            if (re.fullmatch(r"[a-zA-Z0-9_./-]{1,120}", name) and re.fullmatch(r"[A-Za-z0-9_.-]{1,30}", quant)
                    and all(type(v) in (int, float) and 0 < v < 1000000 for v in (ram, speed))):
                lines.append(f"{name} · {quant} · {ram:g} GB · 约 {speed:g} token/s")
                if len(lines) == 5:
                    break
        if lines:
            return "Fairy 后端硬件估算（llama.cpp，4096 上下文），未下载或实测模型。\n" + "\n".join(lines)
    except (AttributeError, OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, RecursionError):
        pass
    finally:
        _SLOT.release()
    return "未能取得可靠的 llmfit 推荐，请核对后端配置和模型目录。"
