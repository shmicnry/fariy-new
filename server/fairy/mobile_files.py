"""Owner's file center. All user path components are opened relative to directory fds."""

import errno
import ctypes
import fcntl
import hashlib
import logging
import mimetypes
import os
import re
import secrets
import stat
import sys
import wave
from functools import lru_cache
from contextlib import contextmanager, ExitStack
from datetime import datetime, timezone
from email.utils import formatdate
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .mac_file_shares import MacFileShares
from . import file_plan
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool


DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
CHUNK = 256 * 1024
MAX_UPLOAD = 512 * 1024 * 1024


def _rename_exclusive(fd, staged, name):
    # Folder locks do not serialize Finder or other applications.
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin" or hasattr(libc, "renameat2"):
        rename, flag = (libc.renameatx_np, 4) if sys.platform == "darwin" else (libc.renameat2, 1)
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        if rename(fd, os.fsencode(staged), fd, os.fsencode(name), flag) != 0:
            code = ctypes.get_errno()
            raise OSError(code, os.strerror(code))
    else:
        os.link(staged, name, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
        os.unlink(staged, dir_fd=fd)


def publish_upload(fd, staged, name):
    _rename_exclusive(fd, staged, name)


def _same_file(fd, name, original):
    current = info_at(fd, name)
    if not os.path.samestat(original, current) or (original.st_size, original.st_mtime_ns) != (
            current.st_size, current.st_mtime_ns):
        raise HTTPException(409, "file_version_changed")
    return current


class FilePath(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class Rename(FilePath):
    name: str = Field(min_length=1, max_length=255)


def parts(path, *, allow_root=False):
    if allow_root and path == "":
        return []
    names = path.split("/")
    if len(path) > 4096 or any(
        not name or name.startswith(".") or "\\" in name or len(name.encode()) > 255
        or any(ord(char) < 32 or ord(char) == 127 for char in name)
        for name in names
    ):
        raise HTTPException(422, "invalid_file_path")
    return names


@contextmanager
def directory(root, names):
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        with ExitStack() as stack:
            fd = os.open(root, DIRECTORY)
            stack.callback(os.close, fd)
            for name in names:
                fd = os.open(name, DIRECTORY, dir_fd=fd)
                stack.callback(os.close, fd)
            yield fd
    except FileExistsError:
        raise HTTPException(409, "file_already_exists")
    except FileNotFoundError:
        raise HTTPException(404, "file_not_found")
    except PermissionError:
        raise HTTPException(403, "file_access_denied")
    except OSError as error:
        if error.errno in (errno.ENOTEMPTY, errno.EISDIR):
            raise HTTPException(409, "folder_not_empty")
        if error.errno in (errno.ELOOP, errno.ENOTDIR):
            raise HTTPException(404, "file_not_found")
        raise


def visible(info):
    return stat.S_ISDIR(info.st_mode) or (stat.S_ISREG(info.st_mode) and info.st_nlink == 1)


def info_at(fd, name):
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if not visible(info):
        raise HTTPException(404, "file_not_found")
    return info


def file_mime(name):
    if name.lower().endswith(".m4a"):
        return "audio/mp4"
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    if mime.startswith("text/") or mime in ("image/svg+xml", "application/xml", "application/javascript",
                                            "application/json") or Path(name).suffix.lower() in (".log", ".md"):
        return "text/plain"
    if mime.startswith(("image/", "audio/", "video/")) or mime == "application/pdf":
        return mime
    return "application/octet-stream"


def file_version(info):
    return f'"{info.st_dev:x}-{info.st_ino:x}-{info.st_ctime_ns:x}-{info.st_mtime_ns:x}-{info.st_size:x}"'


@lru_cache(maxsize=4)
def compact_chat_clip(source):
    from .chat_voice import compact_voice

    return compact_voice(source)


def entry(names, info):
    is_dir = stat.S_ISDIR(info.st_mode)
    return {"path": "/".join(names), "name": names[-1], "size": 0 if is_dir else info.st_size,
            "is_dir": is_dir, "version": file_version(info), "mime_type": "inode/directory" if is_dir else file_mime(names[-1]),
            "modified_at": datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat()}


def byte_range(header, size):
    match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", header)
    if match and size:
        first, last = match.groups()
        if first:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        elif last and int(last) > 0:
            start, end = max(0, size - int(last)), size - 1
        else:
            start, end = 1, 0
        if start <= end:
            return start, end
    raise HTTPException(416, "invalid_range", headers={"Content-Range": f"bytes */{size}"})


def register_mobile_files(api, root: Path, require_owner, audit_delete, *, db=None):
    router = APIRouter(prefix="/files", dependencies=[Depends(require_owner)])

    shares = MacFileShares(root)

    def path_parts(path, *, allow_root=False):
        if path.startswith(".shares/"):
            key, _, relative = path[len(".shares/"):].partition("/")
            if not re.fullmatch("[0-9a-f]{24}", key):
                raise HTTPException(404, "file_not_found")
            return [".shares", key, *parts(relative, allow_root=allow_root)]
        return parts(path, allow_root=allow_root)

    @contextmanager
    def mac_errors():
        try:
            yield
        except PermissionError:
            raise HTTPException(403, "mac_folder_permission_denied")
        except (FileNotFoundError, NotADirectoryError):
            raise HTTPException(404, "file_not_found")
        except FileExistsError:
            raise HTTPException(409, "file_already_exists")
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EISDIR):
                raise HTTPException(409, "folder_not_empty")
            if error.errno == errno.ELOOP:
                raise HTTPException(404, "file_not_found")
            raise

    @contextmanager
    def opened(names):
        if names[:1] == [".shares"]:
            with mac_errors(), shares.open_selected("/".join(names[:2]), names[2:]) as fd:
                yield fd
        else:
            with directory(root, names) as fd:
                yield fd

    @router.get("/roots")
    def shared_roots():
        return shares.roots()

    @router.get("/locations")
    def available_folders(path: str = ""):
        with mac_errors():
            return shares.choices(parts(path, allow_root=True))

    @router.post("/location")
    def choose_folder(body: FilePath):
        with mac_errors():
            return shares.select(parts(body.path))

    @router.get("")
    def listing(path: str = ""):
        names = path_parts(path, allow_root=True)
        with opened(names) as fd:
            rows = []
            for name in os.listdir(fd):
                try:
                    parts(name)
                    rows.append(entry(names + [name], info_at(fd, name)))
                except (HTTPException, FileNotFoundError, UnicodeEncodeError):
                    continue
            return sorted(rows, key=lambda item: (not item["is_dir"], item["name"].casefold()))

    @router.get("/info")
    def info(path: str):
        names = path_parts(path)
        with opened(names[:-1]) as fd:
            return entry(names, info_at(fd, names[-1]))

    @router.post("/folder")
    def create_folder(body: FilePath):
        names = path_parts(body.path)
        with opened(names[:-1]) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.mkdir(names[-1], mode=0o700, dir_fd=fd)
            return entry(names, info_at(fd, names[-1]))

    @router.post("/rename")
    def rename(body: Rename):
        names, target = path_parts(body.path), parts(body.name)
        if len(target) != 1:
            raise HTTPException(422, "invalid_filename")
        with opened(names[:-1]) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            original = info_at(fd, names[-1])
            if body.name != names[-1]:
                _rename_exclusive(fd, names[-1], body.name)
                _same_file(fd, body.name, original)
                if db:
                    try:
                        file_plan.renamed(db, root, body.path, "/".join(names[:-1] + target))
                    except Exception:
                        _same_file(fd, body.name, original)
                        _rename_exclusive(fd, body.name, names[-1])
                        raise
            return entry(names[:-1] + target, _same_file(fd, body.name, original))

    @router.delete("/item")
    def delete(path: str):
        names = path_parts(path)
        with opened(names[:-1]) as fd:
            fcntl.flock(fd, fcntl.LOCK_EX)
            info = info_at(fd, names[-1])
            is_dir = stat.S_ISDIR(info.st_mode)
            operation = secrets.token_hex(16)
            staged = ".deleting-" + operation
            changed = False
            try:
                with audit_delete(path, is_dir, operation):
                    if is_dir:
                        # rmdir atomically enforces the empty-directory rule.
                        os.rmdir(names[-1], dir_fd=fd)
                    else:
                        _rename_exclusive(fd, names[-1], staged)
                        _same_file(fd, staged, info)
                    changed = True
            except Exception:
                if changed:
                    if is_dir:
                        os.mkdir(names[-1], mode=stat.S_IMODE(info.st_mode), dir_fd=fd)
                    else:
                        _same_file(fd, staged, info)
                        _rename_exclusive(fd, staged, names[-1])
                raise
            if not is_dir:
                # The authorized name is gone and the audit committed; cleanup cannot undo the deletion.
                try:
                    _same_file(fd, staged, info)
                    os.unlink(staged, dir_fd=fd)
                except OSError:
                    logging.getLogger(__name__).error("file cleanup pending for operation %s", operation)
        return {"deleted": path}

    @router.put("/content")
    async def upload(path: str, request: Request):
        names = path_parts(path)
        with opened(names[:-1]) as fd:
            staged = ".upload-" + secrets.token_hex(16)
            tmp = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
            try:
                with os.fdopen(tmp, "wb", closefd=False) as output:
                    size = 0
                    sha = hashlib.sha256()
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > MAX_UPLOAD:
                            raise HTTPException(413, "file_upload_too_large")
                        sha.update(chunk)
                        await run_in_threadpool(output.write, chunk)
                def publish():
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    original = os.fstat(tmp)
                    _same_file(fd, staged, original)
                    publish_upload(fd, staged, names[-1])
                    expected = _same_file(fd, names[-1], original)
                    if db:
                        try:
                            file_plan.uploaded(db, root, path, sha.hexdigest(), expected=expected)
                        except Exception:
                            logging.getLogger(__name__).warning("Upload receipt unavailable")
                    return entry(names, _same_file(fd, names[-1], original))
                return await run_in_threadpool(publish)
            finally:
                try:
                    if os.path.samestat(os.fstat(tmp), os.stat(staged, dir_fd=fd, follow_symlinks=False)):
                        os.unlink(staged, dir_fd=fd)
                except FileNotFoundError:
                    pass
                finally:
                    os.close(tmp)

    @router.get("/preview", operation_id="preview_mobile_file")
    @router.get("/download", operation_id="download_mobile_file")
    @router.head("/content", operation_id="head_mobile_file")
    @router.get("/content", operation_id="read_mobile_file")
    def content(path: str, request: Request):
        names = path_parts(path)
        with opened(names[:-1]) as fd:
            fh = os.open(names[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
        return stream_file(fh, names[-1], request)

    api.add_api_route("/upload", upload, methods=["POST"], dependencies=[Depends(require_owner)],
                      operation_id="upload_mobile_file")
    api.include_router(router)


def stream_file(fh, name, request, *, version=None, pinned=None, mime=None, download=False):
    """Own the open descriptor through HEAD, ranged playback, errors and client disconnects."""
    try:
        metadata = os.fstat(fh)
        if not stat.S_ISREG(metadata.st_mode) or not visible(metadata):
            raise HTTPException(404, "file_not_found")
        if pinned is not None and file_plan._version(metadata) != pinned:
            raise HTTPException(409, "file_version_changed")
        size = metadata.st_size
        start, end = 0, size - 1
        etag = f'"{version}"' if version else file_version(metadata)
        expected = request.headers.get("if-match")
        modified = formatdate(metadata.st_mtime, usegmt=True)
        headers = {"Accept-Ranges": "bytes", "ETag": etag, "Last-Modified": modified,
                   "Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
        range_header = request.headers.get("range")
        if (not version and request.method == "GET" and request.url.path.endswith("/content")
                and request.headers.get("accept") == "audio/mp4" and 16_384 <= size <= 8_000_000
                and re.fullmatch(r"Fairy-语音-[a-f0-9-]{36}\.wav", name)):
            try:
                extension, audio = compact_chat_clip(os.pread(fh, size, 0))
            except (OSError, ValueError, wave.Error, EOFError):
                extension = ".wav"
            if extension == ".m4a":
                variant = '"' + hashlib.sha256(audio).hexdigest() + '"'
                if expected is not None and expected != "*" and variant not in (tag.strip() for tag in expected.split(",")):
                    raise HTTPException(412, "file_version_changed", headers={"ETag": variant})
                headers.update({"ETag": variant, "Vary": "Accept"})
                if range_header and request.headers.get("if-range") in (None, variant):
                    left, right = byte_range(range_header, len(audio))
                    headers["Content-Range"] = f"bytes {left}-{right}/{len(audio)}"
                    return Response(audio[left:right + 1], status_code=206, media_type="audio/mp4", headers=headers)
                return Response(audio, media_type="audio/mp4", headers=headers)
        if expected is not None and expected != "*" and etag not in (tag.strip() for tag in expected.split(",")):
            raise HTTPException(412, "file_version_changed", headers={"ETag": etag})
        # Last-Modified has one-second precision. Only an exact strong ETag permits validated resume.
        partial = range_header and request.headers.get("if-range") in (None, etag)
        if partial:
            start, end = byte_range(range_header, size)
            headers["Content-Range"] = f"bytes {start}-{end}/{size}"
        length = end - start + 1
        headers["Content-Length"] = str(length)
        mime = mime or file_mime(name)
        attachment = download or mime == "application/octet-stream" or request.url.path.endswith("/download")
        disposition = "attachment" if attachment else "inline"
        headers["Content-Disposition"] = f"{disposition}; filename*=UTF-8''{quote(name, safe='')}"
        if version:
            headers["Referrer-Policy"] = "no-referrer"
            headers["Cross-Origin-Resource-Policy"] = "same-origin"
        options = dict(status_code=206 if partial else 200, media_type=mime, headers=headers)
        if request.method == "HEAD":
            return Response(**options)
        stream = os.fdopen(fh, "rb")
        fh = None
        def chunks():
            with stream:
                stream.seek(start)
                remaining = length
                while remaining:
                    block = stream.read(min(CHUNK, remaining))
                    if pinned is not None and file_plan._version(os.fstat(stream.fileno())) != pinned:
                        return  # Never continue into a modified edition.
                    if not block:
                        break
                    remaining -= len(block)
                    yield block
        return StreamingResponse(chunks(), background=BackgroundTask(stream.close), **options)
    finally:
        if fh is not None:
            os.close(fh)
