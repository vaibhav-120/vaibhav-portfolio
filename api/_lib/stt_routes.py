"""Speech to text: GET /api/stt warms the engine, POST /api/stt transcribes one spoken question.

Shared by the local API (api/index.py) and the dedicated Vercel STT function (api/stt.py).
"""

from __future__ import annotations

import asyncio
import os
import time

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from . import ratelimit, stt_lib as stt

router = APIRouter()

# Roughly one request per question, plus the occasional noise-triggered clip.
_limiter = ratelimit.Limiter(max_requests=int(os.environ.get("STT_RATE_LIMIT_MAX", "40")))

# The widget sends at most ~20 s of 16 kHz mono 16-bit audio (about 640 KB).
MAX_BYTES = 2_000_000


def _client_key(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for", "")
    return fwd.split(",")[0].strip() or request.headers.get("x-real-ip", "") or "anon"


@router.get("/api/stt")
async def status():
    """Called when the visitor presses Start, so the model is loaded before the first question."""
    t = time.perf_counter()
    try:
        engine = await asyncio.to_thread(stt.warm)
    except stt.SttUnavailable as e:
        return JSONResponse({"ready": False, "reason": str(e)}, status_code=503)
    return {"ready": True, "engine": engine, "loadMs": stt.load_ms(), "ms": round((time.perf_counter() - t) * 1000)}


@router.post("/api/stt")
async def transcribe(request: Request):
    if not _limiter.allow(_client_key(request)):
        return JSONResponse({"error": "rate limited"}, status_code=429)

    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_BYTES:
        return JSONResponse({"error": "audio too large"}, status_code=413)
    wav = await request.body()
    if len(wav) > MAX_BYTES:
        return JSONResponse({"error": "audio too large"}, status_code=413)
    if len(wav) < 1000 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return JSONResponse({"error": "expected a WAV recording"}, status_code=400)

    t = time.perf_counter()
    try:
        text, engine = await stt.transcribe(wav)
    except stt.BadAudio:
        return JSONResponse({"error": "expected 16-bit PCM WAV audio"}, status_code=400)
    except stt.SttUnavailable as e:
        status_code = 429 if e.rate_limited else 503
        return JSONResponse({"error": "speech recognition unavailable"}, status_code=status_code)
    return {"text": text, "engine": engine, "ms": round((time.perf_counter() - t) * 1000)}
