"""Incremental local Ollama output and the authenticated mobile NDJSON response."""
import asyncio
import json
import time

import httpx
from fastapi import HTTPException
from fastapi.responses import StreamingResponse
from pydantic_core import from_json

from .action_check import tentative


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
                if (isinstance(preview, str) and preview.startswith(last) and last != preview
                        and len(preview) <= 16000 and not tentative(preview)):
                    await publish(preview)
                    last = preview
    raise ValueError("incomplete_provider_stream")


HEARTBEAT_SECONDS = 10
MAX_STREAM_JOBS = 16
# Includes local inference, optional cloud fallback and context retrieval.
TURN_DEADLINE_SECONDS = 360


class MobileTurnStreams:
    def __init__(self):
        self.jobs = set()

    async def shutdown(self):
        jobs = tuple(self.jobs)
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    def response(self, run):
        if sum(not job.done() for job in self.jobs) >= MAX_STREAM_JOBS:
            raise HTTPException(503, "turn_stream_busy")

        # Previews contain the complete reply so far. Keep at most two frames,
        # preserving the latest preview and the terminal outcome for a slow reader.
        events = asyncio.Queue(maxsize=2)

        def offer(event):
            if events.full():
                events.get_nowait()
            events.put_nowait(event)

        async def preview(text):
            offer({"preview": text})

        async def perform():
            try:
                async with asyncio.timeout(TURN_DEADLINE_SECONDS):
                    result = await run(preview)
                offer({"turn": result})
            except HTTPException as exc:
                offer({"status": exc.status_code, "error": str(exc.detail)})
            except TimeoutError:
                offer({"status": 504, "error": "turn_timed_out"})
            except Exception:
                offer({"status": 500, "error": "turn_unavailable"})

        def finished(job):
            self.jobs.discard(job)
            if job.cancelled():
                offer({"status": 503, "error": "turn_interrupted"})

        # The app owns the generation after dispatch, even if the phone goes away.
        job = asyncio.create_task(perform())
        self.jobs.add(job)
        job.add_done_callback(finished)

        async def generate():
            heartbeat = '{"heartbeat":true}\n'
            if events.empty():
                yield heartbeat
            while True:
                try:
                    async with asyncio.timeout(HEARTBEAT_SECONDS):
                        event = await events.get()
                except TimeoutError:
                    yield heartbeat
                    continue
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if "preview" not in event:
                    return

        return StreamingResponse(generate(), media_type="application/x-ndjson",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
