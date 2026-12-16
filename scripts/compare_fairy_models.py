#!/usr/bin/env python3
"""Compare fixed synthetic Fairy decisions. No connection unless --local is explicit."""
import argparse
import json
from pathlib import Path
import sys

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
from fairy import model_comparison as benchmark


def main():
    parser = argparse.ArgumentParser(description="Fairy V19 模型对照，只输出评测结果，不修改模型配置。")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--demo", action="store_true", help="离线替身，仅检查评测流程")
    mode.add_argument("--export", action="store_true", help="输出固定虚构输入和校验值")
    mode.add_argument("--replay", nargs=2, type=Path, metavar=("基线答卷", "候选答卷"),
                      help="读取两份 JSON 答卷，各含 model、answers，每项含 case、sha256、answer、elapsed_ms")
    mode.add_argument("--local", nargs=2, metavar=("基线模型:标签", "候选模型:标签"),
                      help="仅本机已安装的两个不同 Ollama 模型，不下载、不启动服务")
    parser.add_argument("--port", type=int, default=11434)
    args = parser.parse_args()
    try:
        if args.demo:
            report = benchmark.compare(benchmark.fixture("替身 A"), benchmark.fixture("替身 B"))
        elif args.export:
            report = benchmark.prompts()
        elif args.local:
            report = benchmark.local(*args.local, port=args.port)
        else:
            report = benchmark.compare(*(json.loads(p.read_bytes()) for p in args.replay))
    except (ValueError, OSError, KeyError, AttributeError, TypeError, httpx.HTTPError):
        parser.error("无法核对答卷、模型或本机服务。没有变更配置，也未改用其他模型。")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if isinstance(report, dict) and (report["candidate"]["failed"] or report["regressions"]):
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
