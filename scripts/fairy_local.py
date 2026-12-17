#!/usr/bin/env python3
"""Install or relocate the macOS loopback service and its PostgreSQL workspace."""

from __future__ import annotations

import argparse
from datetime import datetime
import fcntl
import getpass
import hashlib
import json
import os
from pathlib import Path
import plistlib
import secrets
import stat
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

from fairy import storage_layout as layout, storage_migration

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


def database_url(dialect="postgresql", *, socket=None):
    connection = urlencode({"host": str(socket or SOCKET), "port": PORT}, quote_via=quote)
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


def worker_ready(state_dir, launched):
    """A cached heartbeat from a previous process cannot confirm this launch."""
    status = api("/v2/worker/status")
    if status.get("status") != "running" or status.get("alive") is not True:
        return False
    try:
        pid = int((state_dir / "worker.pid").read_text())
        started = datetime.fromisoformat(status["started_at"]).timestamp()
        heartbeat = datetime.fromisoformat(status["heartbeat_at"]).timestamp()
    except (OSError, KeyError, TypeError, ValueError, OverflowError):
        return False
    return pid > 0 and status.get("pid") == pid and launched <= started <= heartbeat


def postgres_ready(pg):
    result = subprocess.run([pg / "pg_isready", "-h", SOCKET, "-p", PORT],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def choose_folder():
    value = run("/usr/bin/osascript", "-e",
                'POSIX path of (choose folder with prompt "选择 Fairy 的数据文件夹")',
                capture_output=True, text=True).stdout.strip()
    return Path(value)


def ignore_storage(selection, name="fairy-data-v1"):
    git_dir = selection / ".git"
    if git_dir.is_dir():
        if run("git", "-C", selection, "ls-files", "--", name,
               capture_output=True, text=True).stdout.strip():
            raise RuntimeError("目标数据目录已经被 Git 跟踪，请另选目录。")
        ignore = git_dir / "info/exclude"
        existing = ignore.read_bytes() if ignore.exists() else b""
        rule = f"/{name}/".encode()
        if rule not in existing.splitlines():
            atomic(ignore, existing + (b"\n" if existing else b"") + rule + b"\n")
        run("git", "-C", selection, "check-ignore", "-q", name + "/")


def volume_id(path):
    if path.parts[:2] != ("/", "Volumes"):
        return None
    mount = Path(*path.parts[:3])
    if len(path.parts) < 3 or mount.is_symlink() or not os.path.ismount(mount):
        raise RuntimeError(f"请接回并挂载原数据盘：{mount}")
    info = plistlib.loads(run("/usr/sbin/diskutil", "info", "-plist", mount, capture_output=True).stdout)
    if not info.get("VolumeUUID"):
        raise RuntimeError(f"无法核对数据盘标识：{mount}")
    return info["VolumeUUID"]


def bound_root(config):
    root = Path(config["data_dir"])
    identity = volume_id(root)
    marker = root / ".fairy-storage"
    if (config.get("volume_uuid") and identity != config["volume_uuid"]
            or root.resolve() != root or marker.is_symlink() or not marker.is_file()
            or not config.get("marker") or marker.read_text().strip() != config["marker"]):
        raise RuntimeError(f"数据目录标识已变化，请接回原数据盘：{root}")
    version = 12 if layout.is_v12(root) else 1
    if config.get("layout", 1) != version:
        raise RuntimeError("绑定的存储版本与磁盘不一致，未启动服务。")
    return root


def count_records(pg, db_url):
    # Include projected chat history, events, request receipts and version tables.
    query = r"""SELECT format('SELECT %L, count(*) FROM %I.%I', tablename, schemaname, tablename)
               FROM pg_tables WHERE schemaname = current_schema() ORDER BY tablename
               \gexec"""
    return run(pg / "psql", db_url, "-XAt", "--set", "ON_ERROR_STOP=1",
               input=query + "\n", capture_output=True, text=True).stdout.splitlines()


DATA_DIRS = ("state", "models", "backups", "transfers", "integrations", "identity", "files", "skills")


def data_entries(source):
    if source == SUPPORT:
        return [source / name for name in DATA_DIRS if (source / name).exists()]
    if layout.is_v12(source):
        return ([source / name for name in layout.TOP if (source / name).exists()]
                + [source / "storage" / name for name in ("files", "state")])
    return sorted(entry for entry in source.iterdir() if entry.name not in {"database", ".fairy-storage"})


def check_capacity(source, selection, pg, db_url):
    required = 64 * 1024 * 1024  # initial PostgreSQL catalog and WAL
    if db_url:
        size = run(pg / "psql", db_url, "-XAt", "--set", "ON_ERROR_STOP=1", "-c",
                   "SELECT pg_database_size(current_database())", capture_output=True, text=True).stdout
        required += 2 * int(size.strip())  # staging dump plus restored database
    for entry in data_entries(source):
        required += entry.lstat().st_size
        if entry.is_dir() and not entry.is_symlink():
            for directory, _, files in os.walk(entry):
                required += sum((Path(directory) / name).lstat().st_size for name in files)
    if shutil.disk_usage(selection).free < required:
        raise RuntimeError(f"目标可用空间不足，预计至少需要 {required:,} 字节。")


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").digest()


def copy_entry(source, origin, destination):
    if origin.is_symlink():
        resolved = origin.resolve(strict=True)
        if resolved.is_relative_to(source):
            destination.symlink_to(os.path.relpath(resolved, origin.parent))
        elif origin.is_relative_to(source / "models/mlx-env"):
            # The venv's Python executable can reference the host Python installation.
            destination.symlink_to(resolved)
        else:
            raise RuntimeError(f"数据包含指向根目录以外的链接，请先核对：{origin}")
    elif origin.is_dir():
        destination.mkdir(mode=0o700)
        for child in origin.iterdir():
            if origin == source / "state" and child.name in {"worker.pid", "worker-status.json"}:
                continue
            copy_entry(source, child, destination / child.name)
        shutil.copystat(origin, destination)
    elif origin.is_file():
        shutil.copy2(origin, destination)
        if digest(origin) != digest(destination):
            raise RuntimeError(f"文件哈希校验失败：{origin}")
    else:
        raise RuntimeError(f"无法迁移特殊文件：{origin}")


def promote_home(target):
    """Flatten the *staged copy* only. Never merge or overwrite unrelated files."""
    nested = target / "fairy"
    if nested.is_symlink() or (nested.exists() and not nested.is_dir()):
        raise RuntimeError("旧版 fairy 目录冲突，请核对后再迁移。")
    if not nested.exists():
        return
    entries = list(nested.iterdir())
    if any(path.is_symlink() for path in nested.rglob("*")):
        raise RuntimeError("旧版 fairy 目录内有链接，调整层级前请核对。")
    for item in entries:
        path = target / item.name
        if (item.name.casefold() in (*DATA_DIRS, "database", ".fairy-storage", "fairy")
                or path.is_symlink() or path.exists()):
            raise RuntimeError(f"迁移目录冲突，未覆盖任何原件：{item.name}")
    for item in entries:
        item.rename(target / item.name)
    nested.rmdir()


def copy_data(source, target, pg, dump, expected, *, home_root=False, v12=False):
    if v12 or (source != SUPPORT and layout.is_v12(source)):
        plan = storage_migration.stage_files(source, target, support=source == SUPPORT)
        def verify_source():
            if plan != storage_migration.inventory(source, support=source == SUPPORT):
                raise RuntimeError("迁移中原目录有变化，未切换数据根。")
        verify_source()
        marker = initialize_database(target, pg, dump, expected)
        verify_source()
        return marker
    target.mkdir(mode=0o700)
    for origin in data_entries(source):
        copy_entry(source, origin, target / origin.name)
    if source == SUPPORT:
        for name in ("files", "transfers", "fairy"):
            legacy = target / "state" / name
            if legacy.is_dir():
                if (target / name).exists():
                    raise RuntimeError(f"旧版与当前数据目录均有 {name}，请先核对内容。")
                legacy.rename(target / name)
    if home_root and source.name != "fairy":
        promote_home(target)
    return initialize_database(target, pg, dump, expected)


def initialize_database(target, pg, dump, expected, *, socket=None, logs=None):
    """Build a fresh cluster only inside a private staging tree."""
    socket = socket or SOCKET
    logs = logs or LOGS
    url = database_url(socket=socket)
    for name in DATA_DIRS:
        layout.area(target, name).mkdir(mode=0o700, exist_ok=True)
    pg_root = layout.area(target, "database")
    run(pg / "initdb", "-D", pg_root, "--auth-local=peer", "--auth-host=scram-sha-256",
        "--username", OWNER, "--no-locale", "--encoding=UTF8", stdout=subprocess.DEVNULL)
    options = shlex.join(["-h", "", "-k", str(socket), "-p", PORT])
    try:
        run(pg / "pg_ctl", "-D", pg_root, "-l", logs / "postgres-install.log", "-o", options, "-w", "start")
        run(pg / "createdb", "-h", socket, "-p", PORT, "-U", OWNER, "fairy")
        if dump:
            run(pg / "pg_restore", "--exit-on-error", "--no-owner", "--no-acl",
                "--dbname", url, dump)
            if count_records(pg, url) != expected:
                raise RuntimeError("恢复后数据库表记录数不同。")
            dump.rename(target / "backups" / f"migration-{uuid4().hex}.dump")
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
    imports = "import geonamescache, opencc, pypinyin, fastapi, uvicorn, websockets, sqlalchemy, psycopg, httpx, pypdf, psutil, openpyxl"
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
    for name in ("fairy_home.py", "fairy_archive.py"):
        tool = source / "scripts" / name
        if tool.is_file():
            shutil.copy2(tool, script.parent / name)
    if (source / "requirements.lock").is_file():
        shutil.copy2(source / "requirements.lock", stage / "requirements.lock")
    relative = Path("apps/mac-bridge/FairyMacBridge/.build/release/FairyMacBridge")
    bridge = stage / relative
    # TCC grants belong to the selected app, not a copied command-line binary.
    # A service upgrade must not silently replace an explicitly installed bridge.
    current = RUNTIME / relative
    applications = Path.home().resolve() / "Applications"
    installed = {
        applications / name / "Fairy Desktop.app/Contents/MacOS/FairyMacBridge"
        for name in ("Fairy Mac", "Fairy V7")
    }
    if (current.is_symlink() and current.is_file() and os.access(current, os.X_OK)
            and current.resolve() in installed):
        bridge.parent.mkdir(parents=True, exist_ok=True)
        bridge.symlink_to(current.resolve())
    elif (source / relative).is_file():
        bridge.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source / relative, bridge)


def api_agent_environment(saved: bytes) -> dict[str, str]:
    """Only retain explicit API settings from the previous launch agent."""
    doc = plistlib.loads(saved)
    if not isinstance(doc, dict) or doc.get("Label") != label("api"):
        raise ValueError("原 API 启动项标识不匹配，未更改服务。")
    env = doc.get("EnvironmentVariables", {})
    if not isinstance(env, dict):
        raise ValueError("原 API 启动环境格式无效，未更改服务。")
    # Paths, credentials and process arguments belong to the new installation.
    keys = ("FAIRY_ALLOW_LAN", "FAIRY_ALLOWED_HOSTS", "FAIRY_CALL_MODEL")
    result = {key: env[key] for key in keys if key in env}
    if any(not isinstance(value, str) for value in result.values()):
        raise ValueError("原 API 启动配置必须为字符串，未更改服务。")
    return result


def install_agents(python, api_environment=None):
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
        if role == "api" and api_environment:
            doc["EnvironmentVariables"] = api_environment
        if role == "backup":
            doc["StartCalendarInterval"] = {"Hour": 3, "Minute": 0}
        else:
            doc.update(RunAtLoad=True, KeepAlive={"SuccessfulExit": False}, ThrottleInterval=10)
        atomic(plist(role), plistlib.dumps(doc))


def installation_target(selection, old_root, home_root):
    """Follow an existing binding across upgrades unless explicitly switching layouts."""
    if selection.name == "fairy" and (selection / ".fairy-storage").is_file():
        return selection
    current = selection / "fairy"
    legacy = selection / "fairy-data-v1"
    if home_root or old_root.name == "fairy":
        return current
    if old_root == SUPPORT and not legacy.exists() and (current / ".fairy-storage").is_file():
        return current
    return legacy


def plan_v12(source, selection):
    """Read-only preflight. Don't create a token, staging directory or service here."""
    if selection.is_symlink() or not selection.is_dir():
        raise RuntimeError("请指定已存在的独立父目录。")
    selection = selection.resolve(strict=True)
    target = selection / "Fairy"
    if selection == source.parent or selection.is_relative_to(source) or source.is_relative_to(target):
        raise RuntimeError("请使用与原数据和旧工程分开的目录。")
    if any((d / ".git").exists() or (d / ".fairy-storage").exists()
           for d in [selection, *selection.parents]):
        raise RuntimeError("请勿在已有数据、Git 仓库或其子目录中迁移。")
    if os.path.lexists(target):
        raise RuntimeError("目标已存在，不覆盖或合并。")
    plan = storage_migration.inventory(source, support=source == SUPPORT)
    sizes = [x.size for x in plan.values() if stat.S_ISREG(x.mode)]
    return {"target": str(target), "files": len(sizes), "bytes": sum(sizes),
            "interpreter_links": sum(x.link is not None for x in plan.values())}


def install(selection, *, home_root=False, v12=False):
    source = Path(__file__).resolve().parents[1]
    selection = selection.expanduser().absolute()
    if selection.is_symlink():
        raise RuntimeError("请直接选择数据目录，不使用链接。")
    volume = volume_id(selection)
    selection = selection.resolve(strict=True)
    if not selection.is_dir() or volume_id(selection) != volume:
        raise RuntimeError("请选择已挂载的可写数据目录。")
    old_config = CONFIG.read_bytes() if CONFIG.exists() else None
    binding = json.loads(old_config) if old_config else {}
    old_root = bound_root(binding) if binding else SUPPORT
    modern = binding.get("layout") == 12
    # Keep existing deployments on their chosen layout. Adopt a verified restore only
    # on a fresh installation. Never replace the outer legacy project named Fairy.
    found = next((p for p in (selection, selection / "Fairy")
                  if (p / ".fairy-storage").is_file() and layout.is_v12(p)), None)
    if found:
        if home_root or (binding and found != old_root):
            raise RuntimeError("目标位置已有 Fairy 数据。")
        destination, v12 = found, True
    elif v12 or modern:
        destination = Path(plan_v12(old_root, selection)["target"])
        v12 = True
    else:
        destination = installation_target(selection, old_root, home_root)
    selection = destination.parent
    marker_file = destination / ".fairy-storage"
    if destination.is_symlink() or marker_file.is_symlink() or (destination.exists() and not marker_file.is_file()):
        raise RuntimeError("目标位置已有非 Fairy 数据。请另选文件夹。")
    if binding and old_root != destination:
        if destination.exists():
            raise RuntimeError("目标位置已有 Fairy 数据。请选择空目标并保留原目录。")
        if selection.is_relative_to(old_root):
            raise RuntimeError("目标不能位于原数据目录内。")
    if not binding and any(selection.is_relative_to(SUPPORT / name) for name in DATA_DIRS):
        raise RuntimeError("目标不能位于旧版业务目录内。")
    pg = ensure_postgres()
    ignore_storage(selection, destination.name)
    if not TOKEN.exists():
        atomic(TOKEN, secrets.token_urlsafe(32).encode())
    old_database = previous_database()
    if not binding and old_database and marker_file.exists():
        raise RuntimeError("目标位置已有 Fairy 数据。请选择空目标以迁移旧数据库。")
    if not marker_file.exists():
        check_capacity(old_root, selection, pg, old_database)
    if loaded("api") and api("/v2/duplex/status")["active_sessions"]:
        raise RuntimeError("请先结束当前语音会话。")
    previous = {role: (plist(role).read_bytes(), loaded(role)) for role in LABELS if plist(role).is_file()}
    api_environment = api_agent_environment(previous["api"][0]) if "api" in previous else {}
    with (tempfile.TemporaryDirectory(prefix=".fairy-migration-", dir=RUNTIME.parent) as scratch,
          tempfile.TemporaryDirectory(prefix=".fairy-staging-", dir=selection) as staging):
        saved = Path(scratch)
        prior_runtime = RUNTIME.with_name(RUNTIME.name + ".previous-" + uuid4().hex)
        activated = False
        published = False
        try:
            for role in ("backup", "api", "worker"):
                stop(role)
            dump = None
            expected = None
            if old_database and not marker_file.exists():
                dump = Path(staging) / "database.dump"
                run(pg / "pg_dump", "--format=custom", "--no-owner", "--no-acl", "--file", dump, old_database)
                expected = count_records(pg, old_database)
            stop("postgres")
            if marker_file.is_file():
                marker = marker_file.read_text().strip()
            else:
                staged = Path(staging) / "data"
                marker = copy_data(old_root, staged, pg, dump, expected,
                                   home_root=destination.name == "fairy", v12=v12)
                if binding and (CONFIG.read_bytes() != old_config or bound_root(binding) != old_root):
                    raise RuntimeError("迁移中原绑定发生变化，未切换。")
                if os.path.lexists(destination) or volume_id(selection) != volume:
                    raise RuntimeError("迁移中目标目录或挂载发生变化，未切换。")
                staged.rename(destination)
                published = True
                if expected:
                    print(f"已核对 {len(expected)} 个数据库表的记录数。", flush=True)
            atomic(CONFIG, json.dumps({
                "data_dir": str(destination), "marker": marker, "pg_bin": str(pg), "volume_uuid": volume,
                "layout": 12 if v12 else 1,
            }, ensure_ascii=False, indent=2).encode())
            stage = saved / "next-runtime"
            stage_runtime(source, stage)
            if RUNTIME.exists():
                RUNTIME.rename(prior_runtime)
            stage.rename(RUNTIME)
            activated = True
            python = prepare_runtime(RUNTIME)
            password_file = layout.area(destination, "state") / "web-password.json"
            if not password_file.is_file():
                run(python, "-m", "fairy.web_login", password_file,
                    env=dict(os.environ, PYTHONPATH=str(RUNTIME / "server")))
            install_agents(python, api_environment)
            start("postgres")
            wait_for(lambda: postgres_ready(pg), "PostgreSQL")
            start("api")
            wait_for(lambda: api("/healthz")["status"] == "ok", "Fairy API")
            if v12:
                home = api("/v2/home/status")
                if Path(home["directory"]) != destination:
                    raise RuntimeError("服务没有使用新数据根。")
                if home["same_machine"] and home["preferences"]["enabled"]:
                    req = Request(BASE + "/v2/home/sync", method="POST", data=b"",
                                  headers={"Authorization": "Bearer " + TOKEN.read_text().strip()})
                    with urlopen(req, timeout=30) as response:
                        if "counts" not in json.load(response):
                            raise RuntimeError("新目录摘要同步失败。")
            state_dir = layout.area(destination, "state")
            launched = time.time()
            start("worker")
            wait_for(lambda: worker_ready(state_dir, launched), "Fairy worker")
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
                else:
                    plist(role).unlink(missing_ok=True)
            if published and v12 and not destination.is_symlink() and not marker_file.is_symlink():
                # Keep the unpublished copy private. Don't treat it as a valid
                # restore target or overwrite any data that may have arrived.
                if marker_file.is_file() and marker_file.read_text().strip() == marker:
                    failed = destination.with_name(".fairy-failed-" + uuid4().hex)
                    destination.rename(failed)
                    print(f"已回退绑定。失败副本保留在 {failed}", file=sys.stderr)
            failures = []
            for role in LABELS:
                if role in previous and previous[role][1]:
                    try:
                        start(role)
                    except Exception:
                        failures.append(role)
            if failures:
                raise RuntimeError("原绑定和启动配置已恢复，以下旧服务未能重启：" + ", ".join(failures))
            raise
        if prior_runtime.exists():
            shutil.rmtree(prior_runtime)
    print(f"数据目录: {destination}\n本机入口: {BASE}")


def run_service(role):
    config = json.loads(CONFIG.read_text())
    root = bound_root(config)
    # Keep the verified filesystem busy while launchd services use absolute paths.
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.set_inheritable(root_fd, True)
        launch_service(role, root, Path(config["pg_bin"]))
    finally:
        os.close(root_fd)


def launch_service(role, root, pg):
    env = os.environ.copy()
    env.update({
        "PATH": os.pathsep.join([str(pg), "/opt/homebrew/bin", "/usr/local/bin", os.defpath]),
        "LC_ALL": "C",
        "PYTHONPATH": str(RUNTIME / "server"),
        "FAIRY_STATE_DIR": str(layout.area(root, "state")),
        "FAIRY_DATA_ROOT": str(root),
        "FAIRY_FILES_ROOT": str(layout.area(root, "files")),
        "FAIRY_BACKUP_DIR": str(root / "backups"),
        "FAIRY_DATABASE_URL": database_url("postgresql+psycopg"),
        "FAIRY_WEB_PASSWORD_FILE": str(layout.area(root, "state") / "web-password.json"),
        "FAIRY_WHISPER_MODEL": str(root / "models/ggml-small.bin"),
    })
    if role == "postgres":
        cmd = [pg / "postgres", "-D", layout.area(root, "database"), "-h", "", "-k", SOCKET, "-p", PORT]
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
    commands.add_parser("data-root", help="print the verified, bound data root")
    setup = commands.add_parser("install", help="install or select another data folder")
    setup.add_argument("--data-folder", type=Path, help="existing directory, omit to show macOS folder picker")
    mode = setup.add_mutually_exclusive_group()
    mode.add_argument("--home-root", action="store_true", help="keep the legacy flat layout")
    mode.add_argument("--v12", action="store_true", help="在指定父目录下新建 Fairy 英文目录并切换服务")
    commands.add_parser("state-dir", help="print the verified service state path")
    plan = commands.add_parser("plan-v12", help="只读核对迁移目标、路径冲突和文件量")
    plan.add_argument("--data-folder", type=Path, required=True)
    agent = commands.add_parser("run")
    agent.add_argument("role", choices=LABELS)
    args = argparser.parse_args()
    if args.command == "plan-v12":
        source = bound_root(json.loads(CONFIG.read_text())) if CONFIG.exists() else SUPPORT
        print(json.dumps(plan_v12(source, args.data_folder.expanduser()), ensure_ascii=False))
        return
    if args.command in ("data-root", "state-dir"):
        root = bound_root(json.loads(CONFIG.read_text()))
        print(layout.area(root, "state") if args.command == "state-dir" else root)
        return
    if args.command == "run":
        run_service(args.role)
        return
    for directory in (SUPPORT, SOCKET, LOGS, AGENTS):
        directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    SOCKET.chmod(0o700)
    with (SUPPORT / ".storage-install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        install(args.data_folder or choose_folder(), home_root=args.home_root, v12=args.v12)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.CalledProcessError, AssertionError) as error:
        sys.exit(f"Fairy: {error}")
