"""Durable extractive study worker with heartbeat, locking, and crash backoff."""

import argparse
from concurrent.futures import ThreadPoolExecutor, wait
import logging
import fcntl
import json
import os
import signal
import stat
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import live_priority, storage_layout
from .store import Store, now
from .service import Service
from .autonomy import AutonomyService
from .knowledge import KnowledgeService
from .link_fetch import fetch_text
from .models import recover_stale_invocations

HOME_STALL_SECONDS = 300


def status_path(state_dir):
    return Path(state_dir).resolve() / "worker-status.json"


def write_status(state_dir, payload):
    directory = Path(state_dir).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    target = status_path(directory)
    temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
    encoded = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    finally:
        if temporary.exists():
            temporary.unlink(missing_ok=True)


def read_status(state_dir, *, include_home=False):
    target = status_path(state_dir)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    # Paired devices also use the generic status endpoint.
    stalled = data.pop("home_stalled_seconds", None)
    pid = data.get("pid")
    if type(pid) is not int or pid <= 0:
        data["alive"] = False
        return data
    try:
        os.kill(pid, 0)
        data["alive"] = True
    except ProcessLookupError:
        data["alive"] = False
    except PermissionError:
        data["alive"] = True
    if include_home and data["alive"] and type(stalled) is int and stalled >= HOME_STALL_SECONDS:
        data["home_stalled_seconds"] = stalled
    return data


class WorkerLock:
    def __init__(self, state_dir):
        self.path = Path(state_dir).resolve() / "worker.pid"
        self.acquired = False

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Serialize stale-file recovery and PID publication on a stable inode.
        directory_fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            try:
                fcntl.flock(directory_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("worker_already_running") from None
            return self._claim_pid_file()
        finally:
            os.close(directory_fd)

    def _claim_pid_file(self):
        for _ in range(2):
            try:
                descriptor = os.open(
                    self.path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
            except FileExistsError:
                try:
                    existing = int(self.path.read_text(encoding="utf-8").strip())
                except ValueError:
                    self.path.unlink(missing_ok=True)
                    continue
                except FileNotFoundError:
                    continue
                except OSError:
                    raise RuntimeError("worker_lock_unreadable")
                try:
                    os.kill(existing, 0)
                except ProcessLookupError:
                    self.path.unlink(missing_ok=True)
                    continue
                except PermissionError:
                    pass
                raise RuntimeError(f"worker_already_running pid={existing}")
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(str(os.getpid()))
            self.acquired = True
            return self
        raise RuntimeError("worker_lock_unavailable")

    def __exit__(self, *_):
        if self.acquired:
            try:
                owner = int(self.path.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                owner = None
            if owner == os.getpid():
                self.path.unlink(missing_ok=True)


def refresh_due_source(db, autonomy, collector=fetch_text):
    service = KnowledgeService(db)
    current = datetime.now(timezone.utc)
    with db.sessions() as session:
        config = autonomy._config(session)
        if not config.get("source_refresh_enabled", False):
            return None
        daily_limit = int(config.get("source_refresh_daily_limit", 5))
        allowed_hosts = config.get("source_allowed_hosts", [])
        attempts = sum(
            autonomy._is_today(row.created_at)
            for row in service.rows(session, "source_refresh")
        )
        if daily_limit <= 0 or attempts >= daily_limit:
            return None
        sources = {
            row.id: row
            for row in service.rows(session, "material")
            if row.status == "active"
            and json.loads(row.payload).get("source_type") == "web_link"
            and service.source_host_allowed(
                json.loads(row.payload).get("url", ""),
                allowed_hosts,
            )
        }
        schedules = {
            json.loads(row.payload).get("source_id"): row
            for row in service.rows(session, "source_refresh_schedule")
            if row.status == "active"
        }
        due = None
        for source_id, source in sources.items():
            schedule = schedules.get(source_id)
            try:
                next_check = (
                    autonomy._timestamp(json.loads(schedule.payload)["next_check_at"])
                    if schedule
                    else current
                )
            except (TypeError, ValueError):
                next_check = current
            if next_check <= current and (due is None or schedule is None):
                due = (source, schedule)
        if due is None:
            return None
        source, schedule = due

    if schedule is None:
        with db.tx() as session:
            schedule = db.add(
                session,
                "owner",
                "source_refresh_schedule",
                {
                    "source_id": source.id,
                    "next_check_at": current.isoformat(),
                    "consecutive_failures": 0,
                    "last_status": "due",
                },
            )

    interval = int(config.get("source_refresh_interval_hours", 24))
    source_data = json.loads(source.payload)
    result = service.refresh_source(
        source.id,
        source.revision,
        f"auto-source-{source.id}-{source.revision}-{schedule.revision}",
        collector,
    )
    with db.tx() as session:
        schedule = service.get(session, schedule.id, "source_refresh_schedule")
        payload = json.loads(schedule.payload)
        payload.update(
            last_checked_at=current.isoformat(),
            last_status=result["status"],
            last_source_revision=source.revision,
            last_source_url=source_data["url"],
        )
        if result["status"] == "failed":
            failures = int(payload.get("consecutive_failures", 0)) + 1
            delay_hours = min(interval * (2**min(failures, 6)), 168)
            payload.update(
                consecutive_failures=failures,
                next_check_at=(current + timedelta(hours=delay_hours)).isoformat(),
                last_error=result.get("error"),
            )
        elif result["status"] == "changed":
            payload.update(
                consecutive_failures=0,
                next_check_at=None,
                replacement_source_id=result["new_source_id"],
            )
            if schedule.status != "invalidated":
                schedule.status = "invalidated"
                db.add(
                    session,
                    "owner",
                    "source_refresh_schedule",
                    {
                        "source_id": result["new_source_id"],
                        "next_check_at": (
                            current + timedelta(hours=interval)
                        ).isoformat(),
                        "consecutive_failures": 0,
                        "last_status": "version_created",
                    },
                )
        else:
            payload.update(
                consecutive_failures=0,
                next_check_at=(current + timedelta(hours=interval)).isoformat(),
            )
        schedule.revision += 1
        schedule.payload = json.dumps(payload)
        db.emit(
            session,
            "owner",
            "learning.source_auto_checked",
            {
                "source_id": source.id,
                "status": result["status"],
                "schedule_id": schedule.id,
            },
        )
    return result


def dispatch_due_reminders(db):
    """Notify once per schedule. Only the owner can mark a to-do completed."""
    from .card_schedule import prepare_delivery
    from .reminder_delivery import deliver_chat_reminders

    service = Service(db)
    current = datetime.now(timezone.utc)
    schedules = []
    with db.tx() as session:
        for row in service.rows(session, "card"):
            if row.status != "active":
                continue
            data = json.loads(row.payload)
            timed_todo = data.get("subtype") == "todo" and data.get("todo_reminder") is True
            if not timed_todo and data.get("subtype") not in ("reminder", "anniversary"):
                continue
            if prepare_delivery(row, data, current):
                schedules.append((row, data))
        grouped = deliver_chat_reminders(service, session, schedules, current.isoformat())
        for row, data in schedules:
            row.payload = json.dumps(data, ensure_ascii=False)
            ids = grouped.get(data.get("due_turn_id"))
            if ids and ids[0] != row.id:
                continue
            event = {"id": row.id, "title": data.get("title", ""), "remind_at": data["remind_at"]}
            if ids:
                event.update(ids=ids, title=f"有 {len(ids)} 件待办到时间了")
            db.emit(session, "owner", "card.reminder_due", event)
    return [row.id for row, _ in schedules]


def tick(db):
    service = Service(db)
    with db.tx() as s:
        configs = service.rows(s, "config")
        if configs and json.loads(configs[0].payload).get("daily_minutes", 45) == 0:
            return False
        for job in service.rows(s, "job"):
            if job.status != "queued":
                continue
            d = json.loads(job.payload)
            course = service.get(s, d["course_id"], "course")
            if course.status != "active":
                job.status = "cancelled"
                continue
            sources = [service.get(s, x) for x in d["source_ids"]]
            if any(not service.source_eligible(x) for x in sources):
                job.status = "blocked"
                continue
            c = json.loads(course.payload)
            from .learning import chunks

            parts = chunks("\n".join(json.loads(x.payload)["text"] for x in sources))
            index = d.get("read_chunks", 0)
            part = parts[index]
            db.add(
                s,
                "owner",
                "learning_chunk",
                {
                    "course_id": course.id,
                    "source_ids": d["source_ids"] + [course.id],
                    "locations": [
                        loc
                        for source in sources
                        for loc in json.loads(source.payload)
                        .get("extraction", {})
                        .get("segments", [])
                        if loc["start"] < part["end"] and loc["end"] > part["start"]
                    ],
                    **part,
                },
            )
            index += 1
            c.update(
                read_chunks=index,
                total_chunks=len(parts),
                stage="reading" if index < len(parts) else "awaiting_assessment",
                mastered=False,
            )
            course.revision += 1
            d.update(read_chunks=index, checkpoint=index, attempts=d["attempts"] + 1)
            if index == len(parts):
                original = "\n".join(json.loads(x.payload)["text"] for x in sources)
                c.update(
                    notes=original[:4000],
                    notes_method="extractive",
                    notes_truncated=len(original) > 4000,
                    steps_verified=2,
                )
                job.status = "completed"
                d["completed_at"] = now()
                db.emit(s, "owner", "learning.awaiting_assessment", {"id": course.id})
            else:
                db.emit(
                    s,
                    "owner",
                    "learning.chunk_read",
                    {"id": course.id, "read_chunks": index, "total_chunks": len(parts)},
                )
            course.payload = json.dumps(c)
            job.payload = json.dumps(d)
            return True
    return False


class _Forecasts:
    """Keep at most one in-flight city forecast, with no open database session."""

    def __init__(self, submit):
        self.submit = submit
        self.pending = None

    def start(self, request):
        if self.pending is None:
            self.pending = request, self.submit(request.fetch)

    @property
    def ready(self):
        return self.pending is not None and self.pending[1].done()

    def take(self):
        request, future = self.pending
        self.pending = None
        return request, future.result()


class _WaitForCapacity:
    # Passing None would bypass the adaptive contact decision and publish immediately.
    @staticmethod
    def consider(*args):
        return False


def run_cycle(
    db, autonomy, state_dir, started_at, cycle, *, check_initiative=True, heartbeat=None,
    contact_voice=None, forecasts=None
):
    error = None
    summary = {
        "model_invocations_recovered": 0,
        "tick_processed": False,
        "reminders_dispatched": 0,
        "autonomy_candidates_created": 0,
        "autonomy_goals_stopped": 0,
        "source_refresh_status": None,
    }
    # User deadlines have their own transaction and precede background work.
    try:
        summary["reminders_dispatched"] = len(dispatch_due_reminders(db))
    except Exception as exc:
        error = summary["reminder_error"] = type(exc).__name__
    try:
        summary["model_invocations_recovered"] = len(recover_stale_invocations(db))
        summary["autonomy_goals_stopped"] = len(autonomy.enforce_budget())
        if not live_priority.busy(db, include_load=True):
            summary["tick_processed"] = tick(db)
        if not live_priority.busy(db, include_load=True):
            source_result = refresh_due_source(db, autonomy)
            if source_result is not None:
                summary["source_refresh_status"] = source_result["status"]
        if not live_priority.busy(db, include_load=True):
            summary["autonomy_candidates_created"] = len(autonomy.refresh())
    except Exception as exc:
        summary["background_error"] = type(exc).__name__
        error = error or summary["background_error"]
    if error:
        previous = read_status(state_dir) or {}
        if previous.get("error") != error:
            try:
                with db.tx() as session:
                    db.emit(session, "owner", "worker.degraded", {"error": error})
            except Exception:
                # A database outage must not prevent writing the worker heartbeat.
                pass
    if check_initiative or (forecasts and forecasts.ready):
        from .initiative import publish_due, reflect_idle
        try:
            if check_initiative and not live_priority.busy(db, include_load=True):
                summary["idle_reflections_created"] = reflect_idle(db)
            if contact_voice and live_priority.busy(db, include_load=True):
                contact_voice = _WaitForCapacity
            summary["initiative_created"] = bool(publish_due(db, None, contact_voice, forecasts))
            if check_initiative:
                from .embodiment import expire_drafts
                expire_drafts(db)
        except Exception as exc:
            error = error or type(exc).__name__
    # Result events expire after five minutes. Drain one per worker tick,
    # independently of the much slower reflection schedule.
    try:
        from .initiative_push import deliver_pending
        deliver_pending(db, not check_initiative)
    except Exception as exc:
        # A push transport outage must not roll back the in-app message.
        summary["initiative_push_error"] = type(exc).__name__
    publish = heartbeat or write_status
    publish(
        state_dir,
        {
            "pid": os.getpid(),
            "started_at": started_at,
            "heartbeat_at": now(),
            "cycle": cycle,
            "status": "degraded" if error else "running",
            "error": error,
            **summary,
        },
    )
    return error is None


def _home_clock():
    return datetime.now(timezone.utc)


def _home_marker(state_dir):
    path = Path(state_dir) / "home-cycle.json"
    try:
        # Never stall the main loop on a pipe or follow a substituted link.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 1024:
                return {"failures": -1}
            data = json.loads(stream.read(1024))
        if isinstance(data, dict) and data:
            return data
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        pass
    return {"failures": -1}


def _home_status(marker):
    """Only expose typed timestamps and counts, never the worker's exception."""
    if not marker:
        return {"status": "clear", "failures": 0}
    count = marker.get("failures")
    try:
        if type(count) is not int or count < 0:
            raise ValueError
        stamp = datetime.fromisoformat(marker["failed_at" if count else "recovered_at"])
        if not stamp.tzinfo:
            raise ValueError
        stamp = stamp.astimezone(timezone.utc)
        if not count:
            return {"status": "recovered", "failures": 0, "recovered_at": stamp.isoformat()}
        # Ordinary home work checks once a minute. Wait 2, 4, 8, then 15 minutes.
        retry = stamp + timedelta(minutes=min(15, 2 ** min(count, 4)))
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"status": "invalid", "failures": 0}
    current = _home_clock()
    # A wall-clock rollback must not block the next normal scheduler pass.
    return {
        "status": "backoff" if stamp <= current < retry else "due",
        "failures": count,
        "failed_at": stamp.isoformat(),
        "retry_at": retry.isoformat() if current >= stamp else None,
    }


def read_home_status(state_dir):
    return _home_status(_home_marker(state_dir))


def _save_home_marker(state_dir, marker):
    target = Path(state_dir) / "home-cycle.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=target.parent, prefix=".home-cycle-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(marker, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, target)
    finally:
        Path(temp).unlink(missing_ok=True)


def background_cycle(db, state_dir, *, once=False, marker=None):
    # This runs in the existing single background thread, after home duties.
    # Reminder dispatch and the worker heartbeat never wait for an experiment.
    if live_priority.busy(db, include_load=True):
        return True
    result = home_cycle(db, state_dir, once=once, marker=marker)
    if live_priority.busy(db, include_load=True):
        return result
    try:
        from . import growth, growth_storage, outlook

        growth.cycle(db)
        if result and not live_priority.busy(db, include_load=True):
            outlook.reflect(db)
        if not live_priority.busy(db, include_load=True):
            growth_storage.sync(db, state_dir)
    except Exception as exc:
        logging.getLogger(__name__).warning("Growth cycle incomplete: %s", type(exc).__name__)
    if not getattr(db, "standby", False) and not live_priority.busy(db, include_load=True):
        try:
            from . import file_plan, file_scratch

            file_plan.organize(db, state_dir)
            file_scratch.reap()
            from . import wardrobe
            wardrobe.cycle(db)
        except Exception as exc:
            logging.getLogger(__name__).warning("File organization incomplete: %s", type(exc).__name__)
    return result


def home_cycle(db, state_dir, *, once=False, marker=None):
    # The single home thread owns this in-memory copy under WorkerLock. No task,
    # dispatch key or action is stored or resubmitted by the delay mechanism.
    if marker is None:
        marker = _home_marker(state_dir)
    before = _home_status(marker)
    if not once and before["status"] == "backoff":
        return True
    try:
        from .home import HomeService

        HomeService(db, state_dir).tick()
    except Exception:
        logging.getLogger(__name__).warning("Home cycle failed")
        changes = {"failures": before["failures"] + 1, "failed_at": _home_clock().isoformat()}
    else:
        if before["status"] in ("clear", "recovered") and not marker.get("_unsaved"):
            return True
        changes = {"failures": 0, "recovered_at": before.get("recovered_at") or _home_clock().isoformat()}
    marker.clear()
    marker.update(changes)
    try:
        _save_home_marker(state_dir, marker)
    except OSError:
        # A later ordinary pass can publish recovery if the disk was unavailable.
        # This flag belongs only to the in-memory copy and is cleared before writing.
        marker["_unsaved"] = True
        logging.getLogger(__name__).warning("Cannot persist home cycle status")
    return not changes["failures"]


class _HomeWatch:
    """Only the supervisor observes the Future and publishes the atomic heartbeat."""

    def __init__(self):
        self.pending = None
        self.warned = False
        self.latest = {}

    @property
    def busy(self):
        return self.pending is not None and not self.pending.done()

    def track(self, pending):
        self.pending = pending
        self.started = time.monotonic()
        self.warned = False

    def heartbeat(self, directory, payload):
        self.latest = payload
        if self.busy:
            elapsed = int(time.monotonic() - self.started)
            if elapsed >= HOME_STALL_SECONDS:
                if not self.warned:
                    logging.getLogger(__name__).warning("Home cycle stalled")
                    self.warned = True
                payload = {**payload, "home_stalled_seconds": elapsed}
        write_status(directory, payload)

    def finish_once(self, directory):
        # Keep reporting a slow --once without repeating reminders or any work.
        if self.pending is None:
            return 0
        while wait((self.pending,), timeout=60).not_done:
            self.heartbeat(directory, {**self.latest, "heartbeat_at": now()})
        if self.warned:
            self.heartbeat(directory, {**self.latest, "heartbeat_at": now()})
        return 0 if self.pending.result() else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--interval", type=float, default=2.0)
    parser.add_argument("--state-dir")
    args = parser.parse_args()
    state_dir = args.state_dir or str(storage_layout.state_dir())
    if args.status:
        status = read_status(state_dir, include_home=True)
        if status is None:
            print(json.dumps({"status": "missing", "alive": False}))
            return 1
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0 if status.get("alive") else 1
    if args.interval <= 0:
        parser.error("--interval must be greater than zero")

    database_url = os.getenv("FAIRY_DATABASE_URL")
    if not database_url:
        parser.error("FAIRY_DATABASE_URL is required")
    db = Store(database_url)
    from . import embodiment
    if not embodiment.bind(db):
        parser.error("host_read_only")
    autonomy = AutonomyService(db)
    started_at = now()
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    from .handover import serving
    with (serving(db), WorkerLock(state_dir),
          ThreadPoolExecutor(max_workers=1, thread_name_prefix="fairy-home") as pool,
          ThreadPoolExecutor(max_workers=1, thread_name_prefix="fairy-forecast") as forecast_pool):
        from .contact_voice import LocalVoice

        voice = None if args.once else LocalVoice(pool.submit)
        forecasts = None if args.once else _Forecasts(forecast_pool.submit)
        watch = _HomeWatch()
        home_marker = _home_marker(state_dir)
        cycle = 0
        failures = 0
        next_initiative = 0.0
        while not stopping:
            cycle += 1
            due = time.monotonic() >= next_initiative
            if due:
                next_initiative = time.monotonic() + 60
            healthy = run_cycle(
                db,
                autonomy,
                state_dir,
                started_at,
                cycle,
                check_initiative=due,
                contact_voice=voice,
                forecasts=forecasts,
                heartbeat=watch.heartbeat,
            )
            # A slow reader or native app must not delay reminders and the worker heartbeat.
            if due and not stopping and not watch.busy:
                pending = pool.submit(
                    background_cycle, db, state_dir, once=args.once, marker=home_marker
                )
                watch.track(pending)
            if args.once:
                return watch.finish_once(state_dir)
            failures = 0 if healthy else min(failures + 1, 5)
            delay = min(args.interval * (2**failures), 60)
            deadline = time.monotonic() + delay
            while not stopping and (remaining := deadline - time.monotonic()) > 0:
                time.sleep(min(0.25, remaining))
    return 0


if __name__ == "__main__":
    sys.exit(main())
