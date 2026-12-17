"""Typed measurements of Fairy's own data volume. Never accept a path from chat."""
import asyncio
import os
import re
import shutil
import subprocess

import psutil

from .read_tools import Method, Tool


def primary(path, metric):
    disk = shutil.disk_usage(path)
    if 0 <= disk.free <= disk.total and disk.total > 0:
        return round(getattr(disk, metric) / 2**30, 2)


def fallback(path, metric):
    try:
        result = subprocess.run(["/bin/df", "-kP", str(path.absolute())], check=True, timeout=1,
                                capture_output=True, env={"LC_ALL": "C"})
    except subprocess.SubprocessError:
        return None
    row = re.search(rb"\s(\d+)\s+\d+\s+(\d+)\s+\d+%\s", result.stdout)
    if row and int(row[1]) > 0 and int(row[1]) >= int(row[2]):
        return round(int(row[2 if metric == "free" else 1]) / 2**20, 2)


def register(registry, root):
    def volume():
        return next(path for path in (root, *root.parents) if path.exists())

    def disk_method(name, label, lookup, allowed):
        async def read(metric):
            return await asyncio.to_thread(lookup, volume(), metric)
        return Method(name, label, read, allowed)

    async def memory(_):
        return round(psutil.virtual_memory().available / 2**30, 2)

    disk = (disk_method("filesystem", "文件系统读数", lambda p, m: primary(p, m), lambda: True),
            disk_method("df", "系统容量统计", lambda p, m: fallback(p, m), lambda: os.access("/bin/df", os.X_OK)))
    ram = (Method("memory", "系统内存统计", memory, lambda: True),)
    for metric, label, aliases, methods, family, purpose in (
        ("free", "磁盘可用空间", "(?:磁盘|硬盘|存储)(?:空间)?(?:可用空间|剩余空间|还剩多少空间|还剩多少|还有多少空间)",
         disk, "disk", "查询 Fairy 数据所在磁盘的空间"),
        ("total", "磁盘总容量", "(?:磁盘|硬盘|存储)(?:总容量|一共多大|总空间)",
         disk, "disk", "查询 Fairy 数据所在磁盘的空间"),
        ("available", "可用内存", "可用内存|剩余内存|内存还剩多少|内存还有多少",
         ram, "memory", "查询当前主机的可用内存"),
    ):
        intent = re.compile(r"(?:请|帮我|请帮我)?(?:查一下|查查|查询|查看|看看|告诉我)?"
                            r"(?:你|这台电脑|本机|当前主机|Mac(?:mini)?)(?:现在|目前)?的?"
                            rf"(?P<subject>{aliases})(?:有多少|是多少|有多大|多少|多大|呢)?", re.I)
        registry.add(Tool(f"host_{metric}", label, family, purpose, methods, intent=intent, unit=" GiB",
                          metric=metric, bounds=(0, 2**50)))
