"""One voice conversation: STT -> LLM -> TTS, with barge-in and latency metrics."""
import asyncio
import json
import re
import time
from typing import Awaitable, Callable, Optional

from . import config
from .llm import Segmenter, stream_tokens, system_prompt
from .stt import SttOptions, SttStream
from .tts import TtsSession

Send = Callable[[dict], Awaitable[None]]


class TutorSession:
    def __init__(self, send: Send):
        self.send = send
        self.history: list[dict] = []
        self.stt: Optional[SttStream] = None
        self.tts: Optional[TtsSession] = None
        self.reply_task: Optional[asyncio.Task] = None
        self.keepalive_task: Optional[asyncio.Task] = None

    # ---- lifecycle -------------------------------------------------------------
    async def start(self):
        if self.stt:
            return
        self.tts = TtsSession(config.TTS_VOICE, "english")
        self.stt = SttStream(SttOptions(), self.on_stt_event)
        await asyncio.gather(self.tts.connect(), self.stt.connect())
        self.keepalive_task = asyncio.create_task(self._keepalive())
        await self.log(f"session ready: stt={config.STT_MODEL} ({config.STT_MODE}), llm={config.LLM_MODEL}, voice={config.TTS_VOICE}")

    async def audio(self, pcm: bytes):
        if self.stt:
            await self.stt.send_audio(pcm)

    async def close(self):
        await self._interrupt()
        if self.keepalive_task:
            self.keepalive_task.cancel()
        if self.stt:
            await self.stt.close()
        if self.tts:
            await self.tts.close()

    async def _keepalive(self):
        # TTS sessions close after 2 min idle; a conversation has long quiet stretches.
        while True:
            await asyncio.sleep(60)
            try:
                await self.tts.ws.send(json.dumps({"type": "KeepAlive"}))
            except Exception:
                pass

    # ---- STT events --------------------------------------------------------------
    async def on_stt_event(self, msg: dict):
        t = msg.get("type")
        if t == "Begin":
            await self.log(f"STT Begin: {msg.get('configuration', {})}" + (f" WARNING {msg['warning']}" if msg.get("warning") else ""))
        elif t == "Turn":
            await self._on_turn(msg)
        elif t == "Error":
            await self.send({"type": "error", "text": f"STT error {msg.get('error_code')}: {msg.get('error')}"})

    async def _on_turn(self, msg: dict):
        text = msg.get("transcript", "")
        if not msg.get("end_of_turn"):
            await self.send({"type": "partial", "text": text})
            if self._replying() and self._is_real_interruption(text):
                await self._interrupt()
                await self.send({"type": "barge_in"})
            return
        if not msg.get("turn_is_formatted"):
            return
        text = msg.get("utterance") or text
        if not text.strip():
            return
        words = msg.get("words", [])
        speech_end = self.stt.wall_time_of(words[-1]["end"]) if words else None
        eot_ms = (msg["_recv"] - speech_end) * 1000 if speech_end else None
        await self._interrupt()
        await self.send({"type": "user_turn", "text": text})
        self.reply_task = asyncio.create_task(self._reply(text, msg["_recv"], speech_end, eot_ms))

    def _replying(self) -> bool:
        return self.reply_task is not None and not self.reply_task.done()

    @staticmethod
    def _is_real_interruption(text: str) -> bool:
        return len(re.findall(r"[\wÀ-ÿ'-]+", text)) >= config.BARGE_IN_MIN_WORDS

    async def _interrupt(self):
        if self._replying():
            self.reply_task.cancel()
            try:
                await self.reply_task
            except (asyncio.CancelledError, Exception):
                pass
        if self.tts:
            await self.tts.cancel()

    # ---- reply pipeline ------------------------------------------------------------
    async def _reply(self, text, turn_recv, speech_end, eot_ms):
        self.history.append({"role": "user", "content": text})
        messages = [{"role": "system", "content": system_prompt()}] + self.history[-12:]

        t_first_token = t_first_audio = None
        segmenter = Segmenter()
        raw_reply = ""
        # Sentences are queued for TTS as soon as they're complete, so the first one is
        # playing while the LLM is still writing the rest.
        pending: asyncio.Queue = asyncio.Queue()

        async def forward():
            nonlocal t_first_audio
            while True:
                sentence = await pending.get()
                if sentence is None:
                    return
                await self.send({"type": "agent_delta", "text": sentence + " "})
                async for chunk in self.tts.speak(sentence):
                    if t_first_audio is None:
                        t_first_audio = time.perf_counter()
                        await self._metrics(speech_end, turn_recv, t_first_token, t_first_audio, eot_ms)
                    await self.send({"type": "audio", "sample_rate": config.TTS_SAMPLE_RATE, "data": chunk})

        forwarder = asyncio.create_task(forward())
        try:
            async for token in stream_tokens(messages):
                if t_first_token is None:
                    t_first_token = time.perf_counter()
                raw_reply += token
                for sentence in segmenter.feed(token):
                    pending.put_nowait(sentence)
            for sentence in segmenter.flush():
                pending.put_nowait(sentence)
            pending.put_nowait(None)
            await forwarder
        except asyncio.CancelledError:
            forwarder.cancel()
            raw_reply += " [interrupted by user]"
            raise
        except Exception as e:
            forwarder.cancel()
            await self.send({"type": "error", "text": str(e)})
        finally:
            self.history.append({"role": "assistant", "content": raw_reply})
            await self.send({"type": "agent_done", "text": raw_reply})

    async def _metrics(self, speech_end, turn_recv, t_tok, t_audio, eot_ms):
        ms = lambda a, b: (b - a) * 1000 if a and b else None
        await self.send({
            "type": "metrics",
            "eot_ms": eot_ms,
            "llm_ms": ms(turn_recv, t_tok),
            "tts_ms": ms(t_tok, t_audio),
            "total_ms": ms(speech_end, t_audio),
        })

    async def log(self, text: str):
        await self.send({"type": "log", "text": text})
