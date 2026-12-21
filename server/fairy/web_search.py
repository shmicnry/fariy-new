"""Explicit query-only search through the operator's loopback SearXNG container."""
import asyncio
import json
import os
import signal
from pathlib import Path
from contextlib import suppress
from urllib.parse import urlsplit

import httpx

from .service import fail
from .link_fetch import fetch_text as read_page

_RUNTIME = Path.home() / "Library/Application Support/Fairy/browser-runtime"


async def _stop_worker(proc):
    # A cancelled communicate() can leave stdout paused above its high-water
    # mark. Waiting for exit without draining can then block even after SIGKILL.
    async def drain():
        while await proc.stdout.read(65536):
            pass
        await proc.wait()

    for sig in (signal.SIGTERM, signal.SIGKILL):
        if proc.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(proc.pid, sig)
        try:
            await asyncio.wait_for(drain(), 1)
            return
        except TimeoutError:
            continue


async def _worker(script, payload, timeout):
    if not (_RUNTIME / "node_modules/playwright-core").is_dir():
        return None
    try:
        proc = await asyncio.create_subprocess_exec(
            "/opt/homebrew/bin/node", str(Path(__file__).with_name(script)), str(_RUNTIME),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={"HOME": str(Path.home()), "PATH": "/opt/homebrew/bin:/usr/bin:/bin"}, start_new_session=True)
        try:
            request = json.dumps(payload).encode()
            data, _ = await asyncio.wait_for(proc.communicate(request), timeout)
            if proc.returncode == 0 and data and len(data) <= 2_000_000:
                payload = json.loads(data)
                if isinstance(payload, dict):
                    return payload
        finally:
            if proc.returncode is None or not proc.stdout.at_eof():
                await _stop_worker(proc)
    except (OSError, ValueError, TimeoutError):
        return None


async def browser_query(endpoint, query):
    return await _worker("public_search.cjs", dict(endpoint=endpoint, query=query), 23)


async def rendered_page(**request):
    return await _worker("page_observer.cjs", request, 26)


def search_url():
    port = os.getenv("FAIRY_SEARXNG_PORT", "")
    if not port and os.getenv("FAIRY_DATA_ROOT"):
        from pathlib import Path
        config = Path(os.environ["FAIRY_DATA_ROOT"]) / "integrations/searxng.port"
        try:
            port = config.read_text(encoding="ascii").strip()
        except (OSError, UnicodeError):
            return None
    if not port.isascii() or not port.isdigit() or len(port) > 5 or not 0 < int(port) <= 65535:
        return None
    return f"http://127.0.0.1:{int(port)}/search"


async def search(query, transport=None, *, browser=False):
    url = search_url()
    if not url:
        fail(503, "searxng_not_configured")
    if not query.strip():
        fail(422, "search_query_required")
    from .decision import Plan, Method, Invalidated

    async def chrome(_):
        payload = await browser_query(url, query.strip())
        return clean(payload) if payload else None

    async def direct(_):
        try:
            async with httpx.AsyncClient(transport=transport, timeout=18, trust_env=False) as client:
                response = await client.get(url, params={"q": query.strip(), "format": "json"})
                response.raise_for_status()
                return clean(response.json())
        except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
            return None

    methods = [Method("http", "candidates", (), direct, timeout=19)]
    if browser and transport is None:
        methods.insert(0, Method("chrome", "candidates", (), chrome,
                                  valid=lambda item: bool(item["results"]), timeout=24))
    plan = Plan(methods, seconds=44, guard=lambda: search_url() == url)
    try:
        result = await plan.solve("candidates")
    except Invalidated:
        result = None
    if result is None:
        fail(503, "searxng_unavailable")
    if browser:
        result.update(browser=plan.selected["candidates"].key == "chrome", fallback=plan.fallback)
    return result


def clean(payload):
    try:
        rows = []
        results = payload["results"]
        if not isinstance(results, list):
            return None
        for item in results:
            if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                continue
            address = item["url"]
            if len(address) > 2000 or any(ord(ch) < 32 or ch in "\\[]<>" for ch in address):
                continue
            try:
                parsed = urlsplit(address)
            except ValueError:
                continue
            if parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username or parsed.password:
                continue
            rows.append({"title": str(item.get("title") or parsed.hostname)[:300],
                         "url": address, "snippet": str(item.get("content") or "")[:1200]})
            if len(rows) == 12:
                break
        return {"results": rows, "partial": bool(payload.get("unresponsive_engines"))}
    except (KeyError, TypeError, AttributeError):
        return None
