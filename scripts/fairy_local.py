#!/usr/bin/env python3
"""Install or relocate the macOS loopback service and its PostgreSQL workspace."""

from __future__ import annotations

import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import plistlib
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

SUPPORT = Path.home() / "Library/Application Support/Fairy"
RUNTIME = SUPPORT / "worker-runtime"
CONFIG = SUPPORT / "storage.json"
SOCKET = SUPPORT / "db-socket"
TOKEN = SUPPORT / "api-token"
LOGS = Path.home() / "Library/Logs/Fairy"
AGENTS = Path.home() / "Library/LaunchAgents"
BASE = "http://127.0.0.1:8010"
DOMAIN = f"gui/{os.getuid()}"
PORT = "55449"
LABELS = ("postgres", "api", "worker", "backup")
OWNER = getpass.getuser()


def run(*command, **kwargs):
    return subprocess.run([str(arg) for arg in command], check=True, **kwargs)


def atomic(path, data):
    fd, scratch = tempfile.mkstemp(prefix=".fairy-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(scratch, path)
    finally:
        Path(scratch).unlink(missing_ok=True)


def label(role):
    return "io.fairy." + role


def plist(role):
    return AGENTS / (label(role) + ".plist")


def loaded(role):
    return subprocess.run(
        ["launchctl", "print", f"{DOMAIN}/{label(role)}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def stop(role):
    if loaded(role):
        run("launchctl", "bootout", f"{DOMAIN}/{label(role)}")
    for _ in range(60):
        if not loaded(role):
            return
        time.sleep(.25)
    raise RuntimeError(f"Could not stop {label(role)}")


def start(role):
    run("launchctl", "enable", f"{DOMAIN}/{label(role)}")
    run("launchctl", "bootstrap", DOMAIN, plist(role))


def ensure_postgres():
    for candidate in (os.getenv("FAIRY_POSTGRES_BIN"), "/opt/homebrew/opt/postgresql@16/bin",
                      "/usr/local/opt/postgresql@16/bin"):
        if candidate and all((Path(candidate) / name).is_file() for name in
                             ("postgres", "initdb", "pg_ctl", "pg_dump", "pg_restore", "createdb", "psql", "pg_isready")):
            return Path(candidate)
    raise RuntimeError("需要 PostgreSQL 16。安装 Homebrew 的 postgresql@16 后重新运行此命令。")


def database_url(dialect="postgresql"):
    connection = urlencode({"host": str(SOCKET), "port": PORT}, quote_via=quote)
    return f"{dialect}://{quote(OWNER, safe='')}@/fairy?{connection}"


def previous_database():
    if CONFIG.is_file():
        return database_url()
    wrapper = SUPPORT / "run-api.sh"
    if wrapper.is_file():
        for line in wrapper.read_text().splitlines():
            if line.startswith("export FAIRY_DATABASE_URL="):
                return shlex.split(line.split("=", 1)[1])[0].replace("postgresql+psycopg:", "postgresql:", 1)
    return None


def api(path):
    headers = {"Authorization": "Bearer " + TOKEN.read_text().strip()}
    with urlopen(Request(BASE + path, headers=headers), timeout=3) as response:
        return json.load(response)


def wait_for(check, description, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            if check():
                return
        except (OSError, subprocess.CalledProcessError):
            pass
        time.sleep(.4)
    raise RuntimeError(f"{description} did not become ready")


def postgres_ready(pg):
    result = subprocess.run([pg / "pg_isready", "-h", SOCKET, "-p", PORT],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def choose_folder():
    value = run("/usr/bin/osascript", "-e",
                'POSIX path of (choose folder with prompt "选择 Fairy 的数据文件夹")',
                capture_output=True, text=True).stdout.strip()
    return Path(value)


def ignore_storage(selection):
    git_dir = selection / ".git"
    if git_dir.is_dir():
        if run("git", "-C", selection, "ls-files", "--", "fairy-data-v1",
               capture_output=True, text=True).stdout.strip():
            raise RuntimeError("目标数据目录已经被 Git 跟踪，请另选目录。")
        ignore = git_dir / "info/exclude"
        existing = ignore.read_bytes() if ignore.exists() else b""
        if b"/fairy-data-v1/" not in existing.splitlines():
            atomic(ignore, existing + (b"\n" if existing else b"") + b"/fairy-data-v1/\n")
        run("git", "-C", selection, "check-ignore", "-q", "fairy-data-v1/")


def count_records(pg, db_url):
    return run(pg / "psql", db_url, "-XAt", "--set", "ON_ERROR_STOP=1", "-c",
               "SELECT kind, count(*) FROM records GROUP BY kind ORDER BY kind",
               capture_output=True, text=True).stdout.splitlines()


def copy_data(source, target, pg, dump, expected):
    target.mkdir(mode=0o700)
    for folder in ("state", "models", "backups", "transfers", "integrations", "identity"):
        destination = target / folder
        origin = source / folder
        if origin.is_dir():
            shutil.copytree(origin, destination, ignore=shutil.ignore_patterns("worker.pid", "worker-status.json"))
        else:
            destination.mkdir(mode=0o700)
    pg_root = target / "database"
    run(pg / "initdb", "-D", pg_root, "--auth-local=peer", "--auth-host=scram-sha-256",
        "--username", OWNER, "--no-locale", "--encoding=UTF8", stdout=subprocess.DEVNULL)
    options = shlex.join(["-h", "", "-k", str(SOCKET), "-p", PORT])
    try:
        run(pg / "pg_ctl", "-D", pg_root, "-l", LOGS / "postgres-install.log", "-o", options, "-w", "start")
        run(pg / "createdb", "-h", SOCKET, "-p", PORT, "-U", OWNER, "fairy")
        if dump:
            run(pg / "pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                "--dbname", database_url(), dump)
            assert count_records(pg, database_url()) == expected, "Restored record counts differ"
            shutil.copy2(dump, target / "backups" / f"migration-{time.strftime('%Y%m%d-%H%M%S')}.dump")
    finally:
        if (pg_root / "postmaster.pid").exists():
            run(pg / "pg_ctl", "-D", pg_root, "-w", "-m", "fast", "stop")
    marker = secrets.token_hex(24)
    atomic(target / ".fairy-storage", marker.encode())
    return marker


def prepare_runtime(source):
    RUNTIME.mkdir(mode=0o700, exist_ok=True)
    venv = RUNTIME / ".venv"
    python = venv / "bin/python"
    if not python.is_file():
        run(sys.executable, "-m", "venv", venv)
    imports = "import fastapi, uvicorn, websockets, sqlalchemy, psycopg, httpx, pypdf, psutil, openpyxl"
    if subprocess.run([python, "-c", imports], stderr=subprocess.DEVNULL).returncode:
        with tempfile.NamedTemporaryFile(mode="w", suffix=".txt") as lock:
            lines = (source / "requirements.lock").read_text().splitlines()
            lock.write("\n".join(line for line in lines if not line.startswith("pytest==")) + "\n")
            lock.flush()
            run(python, "-m", "pip", "install", "-r", lock.name)
    return python


def stage_runtime(source, stage):
    # Preserve local runtime dependencies and state. Replace the entire shipped payload.
    if RUNTIME.exists():
        def managed_payload(directory, names):
            return {"apps", "scripts", "server", "requirements.lock"} & set(names) if Path(directory) == RUNTIME else set()
        shutil.copytree(RUNTIME, stage, symlinks=True, ignore=managed_payload)
    else:
        stage.mkdir(mode=0o700)
    for relative in ("server", "apps/web"):
        target = stage / relative
        shutil.copytree(source / relative, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    script = stage / "scripts/fairy_local.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / "scripts/fairy_local.py", script)
    if (source / "requirements.lock").is_file():
        shutil.copy2(source / "requirements.lock", stage / "requirements.lock")
    relative = Path("apps/mac-bridge/FairyMacBridge/.build/release/FairyMacBridge")
    bridge = stage / relative
    if (source / relative).is_file():
        bridge.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, bridge)


def install_agents(python):
    for role in LABELS:
        service = label(role)
        doc = {
            "Label": service,
            "ProgramArguments": [str(python), str(RUNTIME / "scripts/fairy_local.py"), "run", role],
            "WorkingDirectory": str(RUNTIME),
            "ProcessType": "Background",
            "StandardOutPath": str(LOGS / f"{role}.log"),
            "StandardErrorPath": str(LOGS / f"{role}-error.log"),
        }
        if role == "backup":
            doc["StartCalendarInterval"] = {"Hour": 3, "Minute": 0}
        else:
            doc.update(RunAtLoad=True, KeepAlive={"SuccessfulExit": False}, ThrottleInterval=10)
        atomic(plist(role), plistlib.dumps(doc))


def install(selection):
    source = Path(__file__).resolve().parents[1]
    selection = selection.expanduser().resolve(strict=True)
    if not selection.is_dir():
        raise RuntimeError("请选择已有目录。")
    destination = selection / "fairy-data-v1"
    marker_file = destination / ".fairy-storage"
    if destination.is_symlink() or (destination.exists() and not marker_file.is_file()):
        raise RuntimeError("目标位置已有非 Fairy 数据。请另选文件夹。")
    old_config = CONFIG.read_bytes() if CONFIG.exists() else None
    binding = json.loads(old_config) if old_config else {}
    old_root = Path(binding["data_dir"]) if binding else SUPPORT
    if marker_file.is_symlink():
        raise RuntimeError("Fairy 数据目录标识是符号链接，请核对磁盘。")
    if destination == old_root and (
        not marker_file.is_file() or marker_file.read_text().strip() != binding.get("marker")
    ):
        raise RuntimeError("数据目录标识已变化，请接回原数据盘后重试。")
    pg = ensure_postgres()
    ignore_storage(selection)
    if not TOKEN.exists():
        atomic(TOKEN, secrets.token_urlsafe(32).encode())
    old_database = previous_database()
    if loaded("api") and api("/v2/duplex/status")["active_sessions"]:
        raise RuntimeError("请先结束当前语音会话。")
    previous = {role: (plist(role).read_bytes(), loaded(role)) for role in LABELS if plist(role).is_file()}
    with tempfile.TemporaryDirectory(prefix=".fairy-migration-", dir=RUNTIME.parent) as scratch:
        saved = Path(scratch)
        prior_runtime = RUNTIME.with_name(RUNTIME.name + ".previous-" + uuid4().hex)
        activated = False
        try:
            for role in ("backup", "api", "worker"):
                stop(role)
            dump = None
            expected = None
            if old_database and not marker_file.exists():
                dump = saved / "database.dump"
                run(pg / "pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", dump, old_database)
                expected = count_records(pg, old_database)
            stop("postgres")
            if marker_file.is_file():
                marker = marker_file.read_text().strip()
            else:
                with tempfile.TemporaryDirectory(prefix=".fairy-staging-", dir=selection) as stage:
                    staged = Path(stage) / "data"
                    marker = copy_data(old_root, staged, pg, dump, expected)
                    staged.rename(destination)
                if expected:
                    print(f"已核对 {len(expected)} 类数据库记录。", flush=True)
            atomic(CONFIG, json.dumps({
                "data_dir": str(destination), "marker": marker, "pg_bin": str(pg),
            }, ensure_ascii=False, indent=2).encode())
            stage = saved / "next-runtime"
            stage_runtime(source, stage)
            if RUNTIME.exists():
                RUNTIME.rename(prior_runtime)
            stage.rename(RUNTIME)
            activated = True
            python = prepare_runtime(RUNTIME)
            password_file = destination / "state/web-password.json"
            if not password_file.is_file():
                run(python, "-m", "fairy.web_login", password_file,
                    env=dict(os.environ, PYTHONPATH=str(RUNTIME / "server")))
            install_agents(python)
            start("postgres")
            wait_for(lambda: postgres_ready(pg), "PostgreSQL")
            start("api")
            wait_for(lambda: api("/healthz")["status"] == "ok", "Fairy API")
            start("worker")
            wait_for(lambda: api("/v2/worker/status")["status"] == "running", "Fairy worker")
            start("backup")
        except BaseException:
            for role in reversed(LABELS):
                stop(role)
            if activated:
                RUNTIME.rename(saved / "failed-runtime")
            if prior_runtime.exists():
                prior_runtime.rename(RUNTIME)
            if old_config is not None:
                atomic(CONFIG, old_config)
            else:
                CONFIG.unlink(missing_ok=True)
            for role in LABELS:
                if role in previous:
                    atomic(plist(role), previous[role][0])
                    if previous[role][1]:
                        start(role)
                else:
                    plist(role).unlink(missing_ok=True)
            raise
        if prior_runtime.exists():
            shutil.rmtree(prior_runtime)
    print(f"数据目录: {destination}\n本机入口: {BASE}")


def run_service(role):
    config = json.loads(CONFIG.read_text())
    root = Path(config["data_dir"])
    if (root / ".fairy-storage").read_text().strip() != config["marker"]:
        raise RuntimeError("Fairy 数据目录不可用或与所选磁盘不符。")
    pg = Path(config["pg_bin"])
    env = os.environ.copy()
    env.update({
        "PATH": os.pathsep.join([str(pg), "/opt/homebrew/bin", "/usr/local/bin", os.defpath]),
        "LC_ALL": "C",
        "PYTHONPATH": str(RUNTIME / "server"),
        "FAIRY_STATE_DIR": str(root / "state"),
        "FAIRY_DATA_ROOT": str(root),
        "FAIRY_BACKUP_DIR": str(root / "backups"),
        "FAIRY_DATABASE_URL": database_url("postgresql+psycopg"),
        "FAIRY_WEB_PASSWORD_FILE": str(root / "state/web-password.json"),
        "FAIRY_WHISPER_MODEL": str(root / "models/ggml-small.bin"),
    })
    if role == "postgres":
        cmd = [pg / "postgres", "-D", root / "database", "-h", "", "-k", SOCKET, "-p", PORT]
    else:
        wait_for(lambda: postgres_ready(pg), "PostgreSQL")
        cmd = [sys.executable, "-m"]
        if role == "api":
            env["FAIRY_TOKEN"] = TOKEN.read_text().strip()
            cmd.extend(["uvicorn", "fairy.asgi:app", "--host", "127.0.0.1", "--port", "8010"])
        elif role == "worker":
            cmd.extend(["fairy.worker", "--interval", "2"])
        else:
            cmd.extend(["fairy.maintenance", "run", env["FAIRY_DATABASE_URL"], root / "backups"])
            run(*cmd, env=env)
            expiry = time.time() - 14 * 86400
            for old in (root / "backups").glob("fairy-*.dump"):
                if old.is_file() and old.stat().st_mtime < expiry:
                    old.unlink()
            return
    os.execvpe(str(cmd[0]), [str(part) for part in cmd], env)


def main():
    argparser = argparse.ArgumentParser(description=__doc__)
    commands = argparser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("install", help="install or select another data folder")
    setup.add_argument("--data-folder", type=Path, help="existing directory, omit to show macOS folder picker")
    agent = commands.add_parser("run")
    agent.add_argument("role", choices=LABELS)
    args = argparser.parse_args()
    if args.command == "run":
        run_service(args.role)
        return
    for directory in (SUPPORT, SOCKET, LOGS, AGENTS):
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    SOCKET.chmod(0o700)
    with (SUPPORT / ".storage-install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install(args.data_folder or choose_folder())


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError, AssertionError) as error:
        sys.exit(f"Fairy: {error}")
