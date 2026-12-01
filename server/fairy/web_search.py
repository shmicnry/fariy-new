"""Explicit query-only search through the operator's loopback SearXNG container."""
import os
from urllib.parse import urlsplit

import httpx

from .service import fail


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


async def search(query, transport=None):
    url = search_url()
    if not url:
        fail(503, "searxng_not_configured")
    if not query.strip():
        fail(422, "search_query_required")
    try:
        async with httpx.AsyncClient(transport=transport, timeout=18, trust_env=False) as client:
            response = await client.get(url, params={"q": query.strip(), "format": "json"})
            response.raise_for_status()
            payload = response.json()
            rows = []
            results = payload["results"]
            if not isinstance(results, list):
                fail(503, "searxng_unavailable")
            for item in results:
                if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                    continue
                address = item["url"]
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
    except (httpx.HTTPError, ValueError, KeyError, TypeError, AttributeError):
        fail(503, "searxng_unavailable")
