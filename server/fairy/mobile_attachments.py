"""Read bounded, owner-selected chat evidence inside the file-center directory."""
import base64
import os
import stat
from pathlib import Path

from fastapi import HTTPException

from .document_extract import extract
from .mobile_files import directory, parts, visible


def attachment_context(root, reference, media_type):
    names = parts(reference)
    suffix = Path(names[-1]).suffix.lower()
    if media_type == "image" and suffix in (".png", ".jpg", ".jpeg", ".webp"):
        limit = 4 * 1024 * 1024
    elif media_type == "file" and suffix in (".txt", ".md", ".pdf", ".docx"):
        limit = 1024 * 1024
    else:
        return {"name": names[-1], "status": "此格式仅提供原文件，未提取内容"}
    try:
        with directory(root, names[:-1]) as fd:
            descriptor = os.open(names[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            with os.fdopen(descriptor, "rb") as file:
                info = os.fstat(file.fileno())
                if not stat.S_ISREG(info.st_mode) or not visible(info) or info.st_size > limit:
                    return {"name": names[-1], "status": "无法在分析限额内读取"}
                data = file.read(limit + 1)
        if len(data) > limit:
            return {"name": names[-1], "status": "文件超过分析限额"}
        if media_type == "image":
            return {"name": names[-1], "image": base64.b64encode(data).decode("ascii")}
        text = extract(data, suffix)["text"]
        return {"name": names[-1], "excerpt": text[:1200], "truncated": len(text) > 1200}
    except (HTTPException, OSError, ValueError):
        return {"name": names[-1], "status": "未能读取附件内容"}
