#!/usr/bin/env python3
"""Export a private Fairy home, verify it, or restore a NEW, unbound macOS workspace."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import UUID

if __name__ == "__main__":
    project = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(project / "server"), str(project)]

import psycopg
from fairy import home_tasks
from fairy.home import _change
from fairy.home_library import revoke
from fairy.home_storage import CATEGORIES, MEDIA, FairyHome
from fairy.mac_file_shares import walk
from fairy.maintenance import backup_database, file_sha256, native_url
from fairy.store import Record, Store, now, view
from psycopg import sql
from sqlalchemy import select

from scripts import fairy_local as local

MANIFEST = "校验清单.json"
DUMP = "数据库.dump"
ASSETS = ("identity", "files", "transfers", "skills", "models")
SHELVES = (*MEDIA, *CATEGORIES)
MAX_MANIFEST = 32 * 1024 * 1024
WITHDRAWALS = {
    "ids": ("home_knowledge", "revoked"),
    "grants": ("home_grant", "revoked"),
    "recipes": ("home_recipe", "rejected"),
    "tasks": ("home_task", "cancelled"),
    "study": ("home_study", "revoked"),
    "life_goals": ("home_life_goal", "cancelled"),
}


def _new_target(source, target):
    if target.is_symlink() or target.exists() or target.resolve().is_relative_to(source.resolve()):
        raise ValueError("target_exists_or_nested")
    if not target.parent.is_dir():
        raise ValueError("target_parent_missing")


def _file(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise ValueError("unsafe_package_entry")
    return os.fdopen(fd, "rb")


def _transfer(source, target=None, *, exporting=False):
    """Only use names listed by the filesystem, never paths supplied by a manifest."""
    files = {}

    def visit(directory, name, relative):
        item = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if stat.S_ISLNK(item.st_mode):
            raise ValueError("unsafe_package_link")
        if stat.S_ISDIR(item.st_mode):
            files[str(relative)] = None
            if target:
                (target / relative).mkdir(mode=0o700)
            with walk(directory, (name,)) as child:
                for entry in os.listdir(child):
                    if entry == ".DS_Store":
                        continue
                    if exporting and (
                        entry.startswith(".") or relative / entry == Path("models/mlx-env")
                    ):
                        continue
                    visit(child, entry, relative / entry)
            return
        with _file(directory, name) as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            if target:
                stream.seek(0)
                with (target / relative).open("xb") as output:
                    os.fchmod(output.fileno(), 0o600)
                    while chunk := stream.read(1024 * 1024):
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if file_sha256(target / relative) != digest:
                    raise ValueError("file_changed_or_copy_failed")
            files[str(relative)] = digest

    with walk(source, ()) as root:
        if exporting:
            # The old layout keeps the shelves beneath fairy-data-v1/fairy. Never
            # enumerate the live cluster, old dumps, login files or provider keys.
            for name in ASSETS:
                if name in os.listdir(root):
                    visit(root, name, Path(name))
            nested = source.name != "fairy"
            if not nested or "fairy" in os.listdir(root):
                with walk(root, ("fairy",) if nested else ()) as home:
                    for name in SHELVES:
                        if name in os.listdir(home):
                            visit(home, name, Path(name))
        else:
            for name in os.listdir(root):
                if name in (MANIFEST, ".DS_Store"):
                    continue
                if name not in (*ASSETS, *SHELVES, DUMP):
                    raise ValueError("unexpected_package_entry")
                visit(root, name, Path(name))
    return files


def _backup(url, destination):
    with psycopg.connect(native_url(url)) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        snapshot = conn.execute("SELECT pg_export_snapshot()").fetchone()[0]
        tables = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname=current_schema()")
        counts = {
            name: conn.execute(
                sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(name))
            ).fetchone()[0]
            for (name,) in tables.fetchall()
        }
        if "records" not in counts or "schema_version" not in counts:
            raise ValueError("fairy_database_required")
        digest = backup_database(url, destination, snapshot=snapshot)["sha256"]
    return counts, digest


def export_home(root, url, package):
    _new_target(root, package)
    with tempfile.TemporaryDirectory(prefix=".fairy-export-", dir=package.parent) as temporary:
        stage = Path(temporary) / "fairy"
        stage.mkdir(mode=0o700)
        files = _transfer(root, stage, exporting=True)
        counts, files[DUMP] = _backup(url, stage / DUMP)
        manifest = json.dumps(
            {"format": 1, "counts": counts, "files": files},
            ensure_ascii=False,
            sort_keys=True,
            indent=2,
        ).encode()
        if len(manifest) > MAX_MANIFEST:
            raise ValueError("manifest_too_large")
        local.atomic(stage / MANIFEST, manifest)
        digest = hashlib.sha256(manifest).hexdigest()
        verify_home(stage, digest)
        _new_target(root, package)
        stage.rename(package)
    return {"package": str(package), "sha256": digest}


def verify_home(package, expected):
    with walk(package, ()) as root, _file(root, MANIFEST) as stream:
        data = stream.read(MAX_MANIFEST + 1)
    if len(data) > MAX_MANIFEST or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("manifest_digest_mismatch")
    manifest = json.loads(data)
    if (
        manifest.get("format") != 1
        or not manifest.get("counts")
        or not manifest.get("files", {}).get(DUMP)
        or manifest["files"] != _transfer(package)
    ):
        raise ValueError("package_integrity_failed")
    return manifest


def export_revocations(url, path):
    """Export only the exact record IDs. No titles, URLs or permission payloads."""
    groups = {}
    with psycopg.connect(native_url(url)) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        for field, (kind, status) in WITHDRAWALS.items():
            rows = conn.execute(
                "SELECT id FROM records WHERE scope='owner' AND kind=%s AND status=%s ORDER BY id",
                (kind, status),
            )
            groups[field] = [str(UUID(rid)) for (rid,) in rows]
    data = json.dumps({"format": "fairy-revocations-v3", **groups}).encode()
    if len(data) > MAX_MANIFEST:
        raise ValueError("manifest_too_large")
    with tempfile.TemporaryDirectory(prefix=".fairy-revocations-", dir=path.parent) as tmp:
        staged = Path(tmp) / "revoked.json"
        local.atomic(staged, data)
        os.link(staged, path)
    count = sum(map(len, groups.values()))
    return {"file": str(path), "count": count, "sha256": hashlib.sha256(data).hexdigest()}


def _revocations(path, expected):
    if path is None and expected is None:
        return {}
    if not path or not expected:
        raise ValueError("revocations_and_digest_required")
    with walk(path.parent, ()) as root, _file(root, path.name) as stream:
        data = stream.read(MAX_MANIFEST + 1)
    if len(data) > MAX_MANIFEST or hashlib.sha256(data).hexdigest() != expected:
        raise ValueError("revocations_digest_mismatch")
    record = json.loads(data)
    if not isinstance(record, dict):
        raise ValueError("invalid_revocations")  # noqa: TRY004 - CLI handles malformed manifests as ValueError.
    version = record.pop("format", None)
    if version == "fairy-revocations-v1":
        fields = {"ids"}  # The original format can only withdraw knowledge versions.
    elif version == "fairy-revocations-v2":
        fields = {"ids", "grants", "recipes", "tasks"}
    elif version == "fairy-revocations-v3":
        fields = set(WITHDRAWALS)
    else:
        raise ValueError("invalid_revocations")
    if set(record) != fields:
        raise ValueError("invalid_revocations")
    for ids in record.values():
        try:
            valid = isinstance(ids, list) and all(
                isinstance(item, str) and str(UUID(item)) == item for item in ids
            )
        except ValueError:
            valid = False
        if not valid:
            raise ValueError("invalid_revocations")
    return record


def _fence_tasks(db, session):
    # Existing stop logic consults saved receipts. An in-flight desktop command
    # without a confirmed outcome must stay unknown, never become retryable.
    running = select(Record).where(
        Record.scope == "owner", Record.kind == "home_task", Record.status == "running"
    )
    for row in session.scalars(running):
        # stop_tasks advances the revision for every running task, including
        # those recovered as unknown or already completed.
        row.payload = json.dumps({**json.loads(row.payload), "approved": False})
    home_tasks.stop_tasks(db, session)
    # Never carry a collection reservation or a live goal into another installation.
    # The restored copy contains no activity after the last exported snapshot.
    from fairy.home_study import stop_direction

    active = select(Record).where(
        Record.scope == "owner", Record.status == "active",
        Record.kind.in_(("home_study", "home_life_goal")),
    )
    closed_at = now()
    for row in session.scalars(active):
        if row.kind == "home_study":
            stop_direction(db, session, row)
        else:
            windows = view(row)["windows"]
            if windows and windows[-1][1] is None:
                windows[-1][1] = closed_at
            _change(row, "paused", windows=windows)


def _apply_withdrawals(db, session, groups):
    for field, ids in groups.items():
        kind, status = WITHDRAWALS[field]
        for start in range(0, len(ids), 500):
            rows = session.scalars(
                select(Record).where(
                    Record.scope == "owner",
                    Record.kind == kind,
                    Record.id.in_(ids[start : start + 500]),
                )
            )
            for row in rows:
                if kind == "home_task":
                    if row.status not in home_tasks.TERMINAL:
                        home_tasks._transition(db, session, row, "cancel", status, approved=False)
                elif kind == "home_study" and row.status == "active":
                    from fairy.home_study import stop_direction

                    stop_direction(db, session, row, remove=True)
                elif kind == "home_life_goal" and row.status in ("active", "paused"):
                    _change(row, status, title="", windows=[])
                elif row.status == "active":
                    if kind == "home_knowledge":
                        revoke(session, row)
                    else:
                        _change(row, status)


def _replay(stage, pg, socket, groups):
    """Reopen only the unbound staging cluster. Any failure prevents publication."""
    cluster = stage / "database"
    options = shlex.join(["-h", "", "-k", str(socket), "-p", local.PORT])
    previous = os.environ.get("FAIRY_DATA_ROOT")
    try:
        local.run(
            pg / "pg_ctl", "-D", cluster, "-l", socket / "replay.log", "-o", options, "-w", "start"
        )
        os.environ["FAIRY_DATA_ROOT"] = str(stage)
        db = Store(local.database_url("postgresql+psycopg", socket=socket))
        try:
            with db.tx() as session:
                _fence_tasks(db, session)
                _apply_withdrawals(db, session, groups)
            FairyHome().sync(db)
        finally:
            db.engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("FAIRY_DATA_ROOT", None)
        else:
            os.environ["FAIRY_DATA_ROOT"] = previous
        if (cluster / "postmaster.pid").exists():
            local.run(pg / "pg_ctl", "-D", cluster, "-w", "-m", "fast", "stop")
    # initialize_database retained a pre-replay copy. Keep it out of the new workspace.
    for dump in (stage / "backups").glob("migration-*.dump"):
        dump.rename(stage.parent / dump.name)


def restore_home(package, selection, expected, pg, *, revocations=None, revocations_sha256=None):
    """Never stop the installed service, reuse its socket or update its binding."""
    target = selection / "fairy"
    _new_target(package, target)
    groups = _revocations(revocations, revocations_sha256)
    manifest = verify_home(package, expected)
    counts = [f"{name}|{count}" for name, count in sorted(manifest["counts"].items())]
    with tempfile.TemporaryDirectory(prefix=".fairy-restore-", dir=selection) as temporary:
        stage = Path(temporary) / "fairy"
        stage.mkdir(mode=0o700)
        if _transfer(package, stage) != manifest["files"]:
            raise ValueError("package_changed_during_restore")
        with tempfile.TemporaryDirectory(prefix="fairy-pg-", dir="/tmp") as socket:
            local.initialize_database(
                stage, pg, stage / DUMP, counts, socket=Path(socket), logs=Path(socket)
            )
            _replay(stage, pg, Path(socket), groups)
        _new_target(package, target)
        stage.rename(target)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    rev = commands.add_parser(
        "export-revocations", help="导出已撤回的资料、共享、技能、研读方向以及已取消的任务和生活目标编号"
    )
    rev.add_argument("file", type=Path, help="新的 JSON 文件，存放在备份目录之外")
    for action in ("export", "verify", "restore"):
        sub = commands.add_parser(action)
        sub.add_argument("package", type=Path)
        if action == "restore":
            sub.add_argument(
                "--revocations", type=Path, help="较新的撤回清单。省略时只恢复备份时点的状态。"
            )
            sub.add_argument("--revocations-sha256", help="导出撤回清单时独立保存的可信 SHA-256")
            sub.add_argument(
                "selection", type=Path, help="existing parent folder for a new fairy directory"
            )
        if action != "export":
            sub.add_argument("--sha256", required=True, help="trusted checksum printed by export")
    args = parser.parse_args()
    if args.command == "verify":
        verify_home(args.package, args.sha256)
        print("校验通过。")
    elif args.command == "restore":
        if bool(args.revocations) != bool(args.revocations_sha256):
            parser.error("--revocations 与 --revocations-sha256 必须同时提供。")
        if not args.revocations:
            print(
                "未提供撤回清单，恢复结果可能保留备份后撤回的知识、共享、技能和已取消的任务。",
                file=sys.stderr,
            )
        target = restore_home(
            args.package,
            args.selection,
            args.sha256,
            local.ensure_postgres(),
            revocations=args.revocations,
            revocations_sha256=args.revocations_sha256,
        )
        print(f"已恢复到 {target}，未切换本机服务。未完成任务不会自动续办，桌面和网页任务需重新批准。")
    elif args.command == "export-revocations":
        url = os.getenv("FAIRY_DATABASE_URL")
        if not url:
            local.bound_root(json.loads(local.CONFIG.read_text()))
            url = local.database_url()
        print(json.dumps(export_revocations(url, args.file), ensure_ascii=False))
    else:
        root, url = os.getenv("FAIRY_DATA_ROOT"), os.getenv("FAIRY_DATABASE_URL")
        if root or url:
            if not root or not url:
                parser.error("请同时指定 FAIRY_DATA_ROOT 和 FAIRY_DATABASE_URL。")
            root = Path(root)
        else:
            config = json.loads(local.CONFIG.read_text())
            root, url = local.bound_root(config), local.database_url()
            os.environ["PATH"] = os.pathsep.join([config["pg_bin"], os.environ.get("PATH", os.defpath)])
        print(json.dumps(export_home(root, url, args.package), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, psycopg.Error, subprocess.SubprocessError) as exc:
        # Do not include connection strings, filenames or pg_dump command lines in logs.
        message = str(exc) if type(exc) is ValueError else type(exc).__name__
        sys.exit(f"Fairy 备份或恢复失败（{message}）")
