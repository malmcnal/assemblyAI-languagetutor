"""Thin async client for AssemblyAI Streaming STT v3.

Shared by the live agent and the eval harness so both exercise exactly the same
configuration. Audio goes up as raw PCM16 binary frames; we read Begin / SpeechStarted /
Turn / Termination events and hand them to a callback.
"""
import asyncio
import bisect
import json
import time
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional
from urllib.parse import urlencode

import websockets

from . import config


@dataclass
class SttOptions:
    target_language: str = "es"
    mode: str = config.STT_MODE
    min_turn_silence_ms: Optional[int] = config.MIN_TURN_SILENCE_MS
    max_turn_silence_ms: Optional[int] = config.MAX_TURN_SILENCE_MS
    use_prompt: bool = True
    keyterms: list[str] = field(default_factory=list)

    def prompt(self) -> str:
        name = config.LANGUAGES[self.target_language][0]
        # A description of the audio, not instructions (per AssemblyAI prompting guide).
        return (
            f"An English-speaking language learner talking to a {name} tutor. "
            f"The learner speaks mostly English but says {name} words and phrases, "
            f"sometimes mispronounced, and pauses while searching for words."
        )

    def query(self) -> dict:
        q = {
            "speech_model": config.STT_MODEL,
            "sample_rate": 16000,
            "encoding": "pcm_s16le",
            "mode": self.mode,
            # Reports language per turn; does NOT constrain transcription.
            "language_detection": "true",
        }
        # Deliberately NOT setting language_codes: it's a bias, and pinning it to the
        # target language makes the learner's English drift, while pinning ["en", "es"]
        # risks the docs' warning that multiple codes can pick the wrong one.
        # Native code-switching + prompt + keyterms handles mixed speech instead.
        if self.min_turn_silence_ms is not None:
            q["min_turn_silence"] = self.min_turn_silence_ms
        if self.max_turn_silence_ms is not None:
            q["max_turn_silence"] = self.max_turn_silence_ms
        if self.use_prompt:
            q["prompt"] = self.prompt()
        if self.keyterms:
            q["keyterms_prompt"] = json.dumps(self.keyterms[:100])
        return q


EventHandler = Callable[[dict], Awaitable[None]]


class SttStream:
    def __init__(self, opts: SttOptions, on_event: EventHandler):
        self.opts = opts
        self.on_event = on_event
        self.ws = None
        self._reader: Optional[asyncio.Task] = None
        self.begin: Optional[dict] = None
        # (audio_ms_sent, wall_clock) pairs, so we can convert a word's audio timestamp
        # back to the wall-clock moment that audio was captured. That's how we measure
        # "user stopped speaking -> final transcript" honestly.
        self._audio_ms = 0.0
        self._clock: list[tuple[float, float]] = []
        self.closed = asyncio.Event()
        self._ended_cleanly = False  # Termination received, or the server sent an Error

    async def connect(self):
        url = f"{config.STT_URL}?{urlencode(self.opts.query())}"
        self.ws = await websockets.connect(
            url, additional_headers={"Authorization": config.API_KEY}, max_size=None
        )
        self._reader = asyncio.create_task(self._read())

    async def send_audio(self, pcm: bytes):
        if not self.ws:
            return
        self._audio_ms += len(pcm) / 32.0  # 16 kHz * 2 bytes = 32 bytes per ms
        self._clock.append((self._audio_ms, time.perf_counter()))
        await self._send(pcm)

    def wall_time_of(self, audio_ms: float) -> Optional[float]:
        """Wall-clock time at which the audio at `audio_ms` was sent upstream."""
        if not self._clock:
            return None
        i = bisect.bisect_left(self._clock, (audio_ms, 0.0))
        i = min(i, len(self._clock) - 1)
        sent_ms, wall = self._clock[i]
        return wall - (sent_ms - audio_ms) / 1000.0

    async def update(self, **fields):
        await self._send(json.dumps({"type": "UpdateConfiguration", **fields}))

    async def force_endpoint(self):
        await self._send(json.dumps({"type": "ForceEndpoint"}))

    async def _send(self, frame):
        # Once the session has ended (error, 3-hour cap, network drop) sends are dropped
        # rather than raised: _read has already reported why, and raising here would take
        # down the browser's connection with an unhandled exception instead.
        if not self.ws or self.closed.is_set():
            return
        try:
            await self.ws.send(frame)
        except websockets.ConnectionClosed:
            pass

    async def close(self):
        if not self.ws:
            return
        try:
            await self.ws.send(json.dumps({"type": "Terminate"}))
            # Keep reading until Termination, or we lose the last transcript.
            await asyncio.wait_for(self.closed.wait(), timeout=5)
        except Exception:
            pass
        await self.ws.close()

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = json.loads(raw)
                if msg.get("type") in ("Termination", "Error"):
                    self._ended_cleanly = True
                if msg.get("type") == "Begin":
                    self.begin = msg
                    got = msg.get("configuration", {}).get("model")
                    if got and got != config.STT_MODEL:
                        # Unknown params are silently ignored, so verify what we got.
                        msg = {**msg, "warning": f"requested {config.STT_MODEL}, got {got}"}
                msg["_recv"] = time.perf_counter()
                await self.on_event(msg)
        except websockets.ConnectionClosed as e:
            if not self._ended_cleanly:
                # Closed without an Error message first (e.g. network drop): surface it.
                code = e.rcvd.code if e.rcvd else None
                reason = (e.rcvd.reason if e.rcvd else "") or "no close frame"
                await self.on_event({"type": "Error", "error_code": code, "error": f"STT connection closed: {reason}"})
        finally:
            self.closed.set()
