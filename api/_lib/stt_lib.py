"""Speech to text for the voice agent (English only).

The browser records one spoken question, encodes it as a short 16 kHz mono WAV
clip, and posts it to /api/stt. This module turns the clip into text, so voice
works the same in every browser and never touches the Web Speech API.

Engine: Moonshine base, a small English speech model run on the server's CPU
with onnxruntime (already installed for Piper). A short question takes about
0.1 s, against 1.5 s or more for a hosted Whisper. The int8 model is ~63 MB and
ships inside the function (api/_data/stt/), so nothing is downloaded at runtime
unless those files are missing.

Fallback: if the local engine can't load, and CF_ACCOUNT_ID / CF_API_TOKEN are
set, the clip goes to Cloudflare Workers AI (Whisper) instead. It is slower but
has a free daily allowance. Set STT_LOCAL=0 to use only Cloudflare.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import re
import sys
import threading
import time
import wave
from pathlib import Path

import httpx

SAMPLE_RATE = 16000
DATA_DIR = Path(__file__).resolve().parent.parent / "_data" / "stt"
CACHE_DIR = Path(os.environ.get("STT_CACHE_DIR", "/tmp/moonshine"))
MODEL_BASE_URL = os.environ.get(
    "STT_MODEL_BASE_URL",
    "https://huggingface.co/onnx-community/moonshine-base-ONNX/resolve/main/onnx",
)
MODEL_FILES = ("encoder_model.onnx", "decoder_model_merged.onnx")
_REMOTE_NAMES = {"encoder_model.onnx": "encoder_model_int8.onnx", "decoder_model_merged.onnx": "decoder_model_merged_int8.onnx"}

# Cloudflare fallback
CF_MODEL = "@cf/openai/whisper-large-v3-turbo"
CF_PROMPT = "Vaibhav Shrivastava, Emnaar, LangGraph, RAG, MCP, FastAPI, Groq, Piper, Hinglish."

# Names the model tends to spell by sound. Add to this list as you hear mistakes.
_FIXES = [
    (re.compile(r"\b(?:em+n?a+r+|im+n?a+r+|am+n?a+r+|e\.?m\.?n\.?a+r+)\b", re.I), "Emnaar"),
    (re.compile(r"\blang\s*graph\b", re.I), "LangGraph"),
    (re.compile(r"\bhealth\s*care\b", re.I), "healthcare"),
    (re.compile(r"\bfast\s*api\b", re.I), "FastAPI"),
]

# Models sometimes "hear" captions in silence or noise. Drop those.
_HALLUCINATION = re.compile(
    r"^\W*(thanks? for watching|thank you for watching|please subscribe|subtitles? by\b.*|www\..*)\W*$",
    re.I,
)


class SttUnavailable(Exception):
    """No engine could transcribe: not configured, rate limited, or failed."""

    def __init__(self, message: str, *, rate_limited: bool = False):
        super().__init__(message)
        self.rate_limited = rate_limited


class BadAudio(ValueError):
    """The upload isn't a usable WAV recording."""


def _log(msg: str) -> None:
    print(f"[stt] {msg}", file=sys.stderr, flush=True)


def _local_enabled() -> bool:
    return os.environ.get("STT_LOCAL", "1") != "0"


def cloudflare_configured() -> bool:
    return bool(os.environ.get("CF_ACCOUNT_ID", "").strip() and os.environ.get("CF_API_TOKEN", "").strip())


def available() -> bool:
    return _local_enabled() or cloudflare_configured()


# ---- Local engine: Moonshine base -------------------------------------------------


def _model_paths() -> tuple[Path, Path]:
    """The bundled model if present, otherwise download it once to /tmp."""
    if all((DATA_DIR / name).exists() for name in MODEL_FILES):
        return DATA_DIR / MODEL_FILES[0], DATA_DIR / MODEL_FILES[1]
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    for name in MODEL_FILES:
        dest = CACHE_DIR / name
        if dest.exists():
            continue
        tmp = dest.with_suffix(dest.suffix + ".part")
        _log(f"downloading {name}")
        with httpx.stream("GET", f"{MODEL_BASE_URL}/{_REMOTE_NAMES[name]}", follow_redirects=True, timeout=60) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        tmp.rename(dest)
    return CACHE_DIR / MODEL_FILES[0], CACHE_DIR / MODEL_FILES[1]


class _Moonshine:
    # Layer, head and head-size counts are read from the model, so tiny (6, 8, 36) and
    # base (8, 8, 52) both work.
    LAYERS, HEADS, HEAD_DIM = 8, 8, 52
    START, EOS = 1, 2

    def __init__(self) -> None:
        import numpy as np
        import onnxruntime as ort

        self.np = np
        enc_path, dec_path = _model_paths()
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = int(os.environ.get("STT_THREADS", "1"))
        opts.inter_op_num_threads = 1
        opts.log_severity_level = 3
        providers = ["CPUExecutionProvider"]
        self.enc = ort.InferenceSession(str(enc_path), opts, providers=providers)
        self.dec = ort.InferenceSession(str(dec_path), opts, providers=providers)
        self.enc_names = {i.name for i in self.enc.get_inputs()}
        self.dec_names = {i.name for i in self.dec.get_inputs()}
        kv = [i for i in self.dec.get_inputs() if i.name.startswith("past_key_values.")]
        self.LAYERS = len({i.name.split(".")[1] for i in kv})
        self.HEADS, self.HEAD_DIM = int(kv[0].shape[1]), int(kv[0].shape[3])
        self.vocab: list[str] = json.loads((DATA_DIR / "vocab.json").read_text(encoding="utf-8"))
        self.lock = threading.Lock()

    def _decode(self, ids: list[int]) -> str:
        out = bytearray()
        for i in ids:
            if i < 3 or i >= len(self.vocab):  # <unk>, <s>, </s> and special tokens
                continue
            piece = self.vocab[i]
            byte = re.fullmatch(r"<0x([0-9A-Fa-f]{2})>", piece)
            out += bytes([int(byte.group(1), 16)]) if byte else piece.replace("▁", " ").encode("utf-8")
        text = out.decode("utf-8", errors="replace")
        return text[1:] if text.startswith(" ") else text

    def transcribe(self, audio) -> str:
        np = self.np
        a = audio[None, :].astype(np.float32, copy=False)
        mask = np.ones(a.shape, dtype=np.int64)
        enc_in = {"input_values": a}
        if "attention_mask" in self.enc_names:
            enc_in["attention_mask"] = mask
        with self.lock:
            hidden = self.enc.run(None, enc_in)[0]
            cache = {
                f"past_key_values.{i}.{kind}.{part}": np.zeros((0, self.HEADS, 1, self.HEAD_DIM), np.float32)
                for i in range(self.LAYERS)
                for kind in ("decoder", "encoder")
                for part in ("key", "value")
            }
            max_len = min(192, int(len(audio) / SAMPLE_RATE * 8) + 8)  # caps runaway repetition
            tokens: list[int] = []
            ids = np.array([[self.START]], dtype=np.int64)
            for step in range(max_len):
                use_cache = step > 0
                inputs = {
                    "input_ids": ids,
                    "encoder_hidden_states": hidden,
                    "use_cache_branch": np.array([use_cache], dtype=bool),
                    **cache,
                }
                if "encoder_attention_mask" in self.dec_names:
                    inputs["encoder_attention_mask"] = mask
                logits, *present = self.dec.run(None, inputs)
                nxt = int(logits[0, -1].argmax())
                if nxt == self.EOS:
                    break
                tokens.append(nxt)
                ids = np.array([[nxt]], dtype=np.int64)
                for key, value in zip(cache, present):
                    if not use_cache or "decoder" in key:
                        cache[key] = value
        return self._decode(tokens)


# Moonshine is erratic on very short clips ("Hi", "Stop", a quick "Hello"): whether it
# answers depends on how much quiet surrounds the word, and no single amount works for
# every word. When it returns nothing for a short clip that clearly holds speech, try
# these (lead, tail) amounts of surrounding quiet, in seconds, and keep the first answer.
_RETRY_SHAPES = [(0.0, 0.2), (0.1, 0.1), (0.0, 0.3), (0.2, 0.0), (0.1, 0.2), (0.0, 0.1), (0.05, 0.25), (0.3, 0.1)]
_RETRY_MAX_SECONDS = 3.0


def _speech_bounds(np, audio):
    """(start, end, noise_rms) of the speech in a clip, from 10 ms energy windows, or None."""
    win = SAMPLE_RATE // 100
    rms = np.sqrt(np.convolve(audio**2, np.ones(win, np.float32) / win, "same"))
    floor = float(np.percentile(rms, 20))
    active = np.where(rms > max(0.02, floor * 4))[0]
    if len(active) < 8:  # under ~80 ms of sound: a tap or a click, not a word
        return None
    return int(active.min()), int(active.max()), floor


def _recognize(engine: _Moonshine, audio) -> str:
    text = engine.transcribe(audio)
    if text.strip() or len(audio) > _RETRY_MAX_SECONDS * SAMPLE_RATE:
        return text
    np = engine.np
    bounds = _speech_bounds(np, audio)
    if not bounds:
        return text
    start, end, floor = bounds
    rng = np.random.default_rng(0)

    def quiet(seconds: float):  # the same kind of background the mic recorded
        return (rng.standard_normal(int(seconds * SAMPLE_RATE)) * floor).astype(np.float32)

    speech = audio[start:end]
    for lead, tail in _RETRY_SHAPES:
        before = audio[max(0, start - int(lead * SAMPLE_RATE)):start]
        after = audio[end:end + int(tail * SAMPLE_RATE)]
        clip = np.concatenate(
            [quiet(max(0.0, lead - len(before) / SAMPLE_RATE)), before, speech, after,
             quiet(max(0.0, tail - len(after) / SAMPLE_RATE))]
        )
        retry = engine.transcribe(clip)
        if retry.strip():
            _log(f"retried a short clip with lead {lead}s, tail {tail}s")
            return retry
    return ""


_engine: _Moonshine | None = None
_engine_lock = threading.Lock()
_load_ms = 0
_load_error: tuple[float, str] | None = None  # (when, message): don't retry a failing load on every request


def get_engine() -> _Moonshine:
    """Load the model once per instance. Blocks the calling request until ready."""
    global _engine, _load_ms, _load_error
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is None:
            if _load_error and time.monotonic() - _load_error[0] < 30:
                raise RuntimeError(_load_error[1])
            t = time.perf_counter()
            try:
                _engine = _Moonshine()
                try:  # one throwaway run, so the first real question doesn't pay for ONNX's lazy setup
                    np = _engine.np
                    _engine.transcribe((np.random.default_rng(1).standard_normal(SAMPLE_RATE) * 0.01).astype(np.float32))
                except Exception:
                    pass
            except Exception as e:
                _load_error = (time.monotonic(), f"{type(e).__name__}: {e}")
                raise
            _load_error = None
            _load_ms = round((time.perf_counter() - t) * 1000)
            _log(f"moonshine loaded in {_load_ms} ms")
    return _engine


def load_ms() -> int:
    return _load_ms


def warm() -> str:
    """Load the engine ahead of the first question (the widget calls this on Start).
    Returns the engine that will be used. Raises SttUnavailable if there is none."""
    if _local_enabled():
        try:
            get_engine()
            return "moonshine"
        except Exception as e:
            _log(f"local engine unavailable: {type(e).__name__}: {e}")
    if cloudflare_configured():
        return "cloudflare"
    raise SttUnavailable("no speech-to-text engine is available")


def _wav_to_audio(wav: bytes):
    """Decode a PCM16 WAV into mono float32 at 16 kHz."""
    import numpy as np

    try:
        with wave.open(io.BytesIO(wav)) as w:
            channels, width, rate = w.getnchannels(), w.getsampwidth(), w.getframerate()
            frames = w.readframes(w.getnframes())
    except (wave.Error, EOFError) as e:
        raise BadAudio(f"unreadable WAV: {e}") from e
    if width != 2 or channels < 1:
        raise BadAudio("expected 16-bit PCM audio")
    audio = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
    if channels > 1:
        audio = audio[: len(audio) // channels * channels].reshape(-1, channels).mean(axis=1)
    if rate != SAMPLE_RATE and len(audio):
        n = int(len(audio) * SAMPLE_RATE / rate)
        audio = np.interp(np.linspace(0, len(audio) - 1, n), np.arange(len(audio)), audio).astype(np.float32)
    return audio


# ---- Fallback: Cloudflare Workers AI (Whisper) ----------------------------------------

_client: httpx.AsyncClient | None = None
_client_loop: asyncio.AbstractEventLoop | None = None


def _get_client() -> httpx.AsyncClient:
    global _client, _client_loop
    loop = asyncio.get_running_loop()
    if _client is None or _client.is_closed or _client_loop is not loop:
        _client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0),
            limits=httpx.Limits(max_keepalive_connections=3, keepalive_expiry=120),
        )
        _client_loop = loop
    return _client


async def warm_connection() -> None:
    """Open the connection to Cloudflare ahead of the first question (fallback only)."""
    if not cloudflare_configured():
        return
    try:
        await _get_client().head("https://api.cloudflare.com/", timeout=3.0)
    except Exception:
        pass


async def _transcribe_cloudflare(wav: bytes) -> str:
    account = os.environ.get("CF_ACCOUNT_ID", "").strip()
    token = os.environ.get("CF_API_TOKEN", "").strip()
    if not account or not token:
        raise SttUnavailable("speech-to-text is not configured")
    body: dict = {"audio": base64.b64encode(wav).decode("ascii"), "language": os.environ.get("STT_LANGUAGE", "en")}
    prompt = os.environ.get("STT_PROMPT", CF_PROMPT).strip()
    if prompt:
        body["initial_prompt"] = prompt
    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{CF_MODEL}"
    try:
        resp = await _get_client().post(url, headers={"Authorization": f"Bearer {token}"}, json=body)
    except httpx.HTTPError as e:
        _log(f"cloudflare request failed: {type(e).__name__}: {e}")
        raise SttUnavailable("speech-to-text request failed") from e
    if resp.status_code != 200:
        _log(f"cloudflare HTTP {resp.status_code}: {resp.text[:300]}")
        raise SttUnavailable(f"speech-to-text returned HTTP {resp.status_code}", rate_limited=resp.status_code == 429)
    try:
        return str(resp.json()["result"]["text"])
    except (ValueError, KeyError, TypeError) as e:
        _log(f"cloudflare unexpected response: {resp.text[:300]}")
        raise SttUnavailable("speech-to-text returned an unexpected response") from e


# ---- Public entry point -----------------------------------------------------------------


def _tidy(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    if not re.search(r"[A-Za-z0-9]", text):  # empty, or only punctuation
        return ""
    if _HALLUCINATION.match(text):
        return ""
    prompt = os.environ.get("STT_PROMPT", CF_PROMPT).strip()
    if prompt and text.lower().strip(" .") == prompt.lower().strip(" ."):
        return ""  # Whisper echoed the vocabulary hint back on a noisy clip
    for pattern, replacement in _FIXES:
        text = pattern.sub(replacement, text)
    return text[:500]


async def transcribe(wav: bytes) -> tuple[str, str]:
    """Return (transcript, engine). The transcript is "" if no speech was recognized.
    Raises BadAudio for an unusable upload and SttUnavailable if no engine worked."""
    audio = _wav_to_audio(wav)
    if len(audio) < SAMPLE_RATE // 10 or float(abs(audio).max()) < 0.01:
        return "", "none"  # under 0.1 s, or silence

    peak = float(abs(audio).max())
    if peak < 0.5:
        # The phone's automatic gain is still ramping up on the first words, so they arrive
        # quiet; Moonshine misses quiet short words ("Hi": 1 of 12 heard) but not loud ones.
        audio = (audio * (0.9 / peak)).astype(audio.dtype)

    def done(text: str, engine: str, started: float) -> tuple[str, str]:
        # Clip length and loudness, never the words, so "it didn't hear me" can be diagnosed from the logs.
        _log(
            f"{len(audio) / SAMPLE_RATE:.2f}s clip, peak {peak:.2f} -> "
            f"{len(text)} chars via {engine} in {round((time.perf_counter() - started) * 1000)} ms"
        )
        return text, engine

    started = time.perf_counter()
    if _local_enabled():
        try:
            text = await asyncio.to_thread(lambda: _recognize(get_engine(), audio))
            return done(_tidy(text), "moonshine", started)
        except Exception as e:
            _log(f"local engine failed: {type(e).__name__}: {e}")
    if not cloudflare_configured():
        raise SttUnavailable("speech-to-text engine failed and no fallback is configured")
    return done(_tidy(await _transcribe_cloudflare(wav)), "cloudflare", started)
