"""Password authentication for the loopback web workspace."""

from __future__ import annotations

import argparse
from collections import deque
from getpass import getpass
from hashlib import scrypt
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
import time
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .service import fail


COOKIE = "fairy_web_session"
SESSION_SECONDS = 12 * 60 * 60


def matching_origin(origin: str | None, host: str | None, port: int | None, scheme: str) -> bool:
    try:
        parsed = urlsplit(origin or "")
        return bool(host and parsed.hostname == host and parsed.port == port and parsed.scheme == scheme)
    except ValueError:
        return False


class PasswordInput(BaseModel):
    password: str = Field(min_length=1, max_length=256)


class WebLogin:
    def __init__(self, password_file: str | None):
        self.path = Path(password_file) if password_file else None
        self.sessions: dict[str, tuple[float, int]] = {}
        self.failures: deque[float] = deque(maxlen=6)

    def authenticated(self, session: str | None) -> bool:
        current = self.sessions.get(session) if session else None
        if not self.path or not current or current[0] <= time.monotonic():
            return False
        try:
            return current[1] == self.path.stat().st_mtime_ns
        except OSError:
            return False

    def bearer_session(self, authorization: str) -> str | None:
        prefix = "Bearer fs_"
        if not authorization.startswith(prefix):
            return None
        session = authorization[len(prefix):]
        return session if self.authenticated(session) else None

    @staticmethod
    def password_hash(password: str, salt: bytes) -> str:
        return scrypt(password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=64 * 1024**2).hex()

    def set_password(self, password: str, *, replace: bool = False) -> None:
        if not 8 <= len(password) <= 256:
            fail(422, "password_too_short")
        salt = secrets.token_bytes(16)
        result = {"salt": salt.hex(), "digest": self.password_hash(password, salt)}
        descriptor, temp = tempfile.mkstemp(prefix=".web-password-", dir=self.path.parent)
        try:
            with os.fdopen(descriptor, "w") as handle:
                json.dump(result, handle)
                handle.flush()
                os.fsync(handle.fileno())
            if replace:
                os.replace(temp, self.path)
            else:
                try:
                    os.link(temp, self.path)
                except FileExistsError:
                    fail(409, "password_already_configured")
        finally:
            Path(temp).unlink(missing_ok=True)

    def require_origin(self, request: Request) -> None:
        if not matching_origin(
            request.headers.get("origin"), request.url.hostname, request.url.port, request.url.scheme
        ):
            fail(403, "same_origin_required")

    def register(self, app: FastAPI) -> None:
        @app.get("/auth/session")
        async def status(request: Request):
            session = request.cookies.get(COOKIE)
            return JSONResponse({
                "mode": "password",
                "setup_required": not bool(self.path and self.path.is_file()),
                "authenticated": self.authenticated(session),
            }, headers={"Cache-Control": "no-store"})

        @app.post("/api/v1/auth/login")
        @app.post("/auth/login")
        async def login(body: PasswordInput, request: Request):
            self.require_origin(request)
            if not self.path or not self.path.is_file():
                fail(503, "web_password_unavailable")
            moment = time.monotonic()
            while self.failures and self.failures[0] <= moment - 60:
                self.failures.popleft()
            if len(self.failures) >= 6:
                fail(429, "web_login_rate_limited")
            with self.path.open() as stream:
                record = json.load(stream)
                version = os.fstat(stream.fileno()).st_mtime_ns
            digest = self.password_hash(body.password, bytes.fromhex(record["salt"]))
            verified = secrets.compare_digest(record["digest"], digest)
            if not verified:
                self.failures.append(moment)
                fail(401, "web_login_failed")
            self.failures.clear()
            self.sessions.pop(request.cookies.get(COOKIE), None)
            self.sessions = {key: value for key, value in self.sessions.items() if value[0] > moment and value[1] == version}
            if len(self.sessions) >= 128:
                self.sessions.pop(next(iter(self.sessions)))
            session = secrets.token_urlsafe(32)
            self.sessions[session] = (moment + SESSION_SECONDS, version)
            if request.url.path == "/api/v1/auth/login":
                return JSONResponse({"access_token": "fs_" + session,
                                     "token_type": "Bearer", "expires_in": SESSION_SECONDS},
                                    headers={"Cache-Control": "no-store"})
            response = JSONResponse({"authenticated": True}, headers={"Cache-Control": "no-store"})
            response.set_cookie(
                COOKIE, session, max_age=SESSION_SECONDS, httponly=True,
                samesite="strict", secure=request.url.scheme == "https",
            )
            return response

        @app.post("/api/v1/auth/refresh")
        async def refresh_mobile(request: Request):
            old = self.bearer_session(request.headers.get("authorization", ""))
            if not old:
                fail(401, "unauthorized")
            _, version = self.sessions.pop(old)
            new = secrets.token_urlsafe(32)
            self.sessions[new] = (time.monotonic() + SESSION_SECONDS, version)
            return JSONResponse({"access_token": "fs_" + new, "token_type": "Bearer",
                                 "expires_in": SESSION_SECONDS}, headers={"Cache-Control": "no-store"})

        @app.post("/api/v1/auth/logout")
        async def logout_mobile(request: Request):
            session = self.bearer_session(request.headers.get("authorization", ""))
            if session:
                self.sessions.pop(session, None)
            return JSONResponse({"authenticated": False}, headers={"Cache-Control": "no-store"})

        @app.post("/auth/logout")
        async def logout(request: Request):
            self.require_origin(request)
            self.sessions.pop(request.cookies.get(COOKIE), None)
            response = JSONResponse({"authenticated": False}, headers={"Cache-Control": "no-store"})
            response.delete_cookie(COOKIE, httponly=True, samesite="strict", secure=request.url.scheme == "https")
            return response


def main():
    parser = argparse.ArgumentParser(description="Set a Fairy password on the service machine")
    parser.add_argument("password_file", type=Path)
    parser.add_argument("--stdin", action="store_true")
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    if args.stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass("设置 Fairy 密码（至少 8 个字符）: ")
        if password != getpass("再次输入 Fairy 密码: "):
            parser.exit(1, "两次输入不一致。\n")
    if not 8 <= len(password) <= 256:
        parser.exit(1, "密码需要 8 到 256 字符。\n")
    if args.password_file.exists() and not args.replace:
        parser.exit(1, "此目录已配置密码。\n")
    WebLogin(str(args.password_file)).set_password(password, replace=args.replace)
    print("Fairy 密码已配置。")


if __name__ == "__main__":
    main()
