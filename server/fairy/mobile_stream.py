"""Incremental local Ollama output and the authenticated mobile NDJSON response."""
import asyncio
import json
import time
from contextlib import suppress

import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic_core import from_json


async def ollama_stream(url, timeout, payload, transport, publish):
    # Only the user-facing reply is projected. Structured memory proposals stay private.
    async with asyncio.timeout(timeout), httpx.AsyncClient(
        transport=transport, timeout=timeout, trust_env=False, follow_redirects=False
    ) as client:
        async with client.stream("POST", url, json={**payload, "stream": True}) as response:
            response.raise_for_status()
            raw = bytearray()
            total = 0
            last = ""
            stamp = 0
            async for line in response.aiter_lines():
                if not line:
                    continue
                total += len(line.encode())
                if total > 4_194_304:
                    raise ValueError("provider_stream_limit")
                part = json.loads(line)
                raw.extend(part["message"]["content"].encode())
                if len(raw) > 1_048_576:
                    raise ValueError("provider_output_limit")
                if part.get("done") is True:
                    part["message"]["content"] = raw.decode()
                    return part
                if time.monotonic() - stamp < 0.08:
                    continue
                stamp = time.monotonic()
                try:
                    obj = from_json(bytes(raw), allow_partial="trailing-strings")
                except ValueError:
                    continue
                preview = obj.get("reply") if isinstance(obj, dict) else None
                if isinstance(preview, str) and preview.startswith(last) and last != preview and len(preview) <= 16000:
                    await publish(preview)
                    last = preview
    raise ValueError("incomplete_provider_stream")


def mobile_turn_response(run):
    async def generate():
        events = asyncio.Queue(maxsize=8)
        async def preview(text):
            await events.put({"preview": text})
        async def perform():
            try:
                result = await run(preview)
                await events.put({"turn": result})
            except HTTPException as exc:
                await events.put({"status": exc.status_code, "error": str(exc.detail)})
            except Exception:
                await events.put({"status": 500, "error": "turn_unavailable"})
        job = asyncio.create_task(perform())
        try:
            while True:
                event = await events.get()
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if "preview" not in event:
                    return
        finally:
            job.cancel()
            with suppress(asyncio.CancelledError):
                await job

    return StreamingResponse(generate(), media_type="application/x-ndjson",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
