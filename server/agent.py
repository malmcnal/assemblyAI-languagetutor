"""One tutoring conversation: STT -> LLM -> language-routed TTS, with barge-in and metrics."""
import asyncio
import json
import re
import time
from typing import Awaitable, Callable, Optional

from . import config
from .llm import Segmenter, stream_tokens, system_prompt
from .stt import SttOptions, SttStream
from .tts import TtsSession
from .turns import looks_incomplete

Send = Callable[[dict], Awaitable[None]]
LOW_CONFIDENCE = 0.6


class TutorSession:
    def __init__(self, send: Send):
        self.send = send
        self.lang = "es"
        self.history: list[dict] = []
        self.keyterms: list[str] = []
        self.stt: Optional[SttStream] = None
        self.tts_en: Optional[TtsSession] = None
        self.tts_target: Optional[TtsSession] = None
        self.tts_failed = False
        self.reply_task: Optional[asyncio.Task] = None
        self.keepalive_task: Optional[asyncio.Task] = None
        # Continuation handling: if the learner keeps talking before the tutor has really
        # started answering, treat it as one question rather than two.
        self.last_turn: Optional[dict] = None
        self.merge_from: Optional[dict] = None
        self.reply_audio_s = 0.0
        # Hold: a final turn that looks unfinished ("How do I say...") waits briefly for more.
        self.held: Optional[dict] = None
        self.hold_task: Optional[asyncio.Task] = None

    # ---- lifecycle -------------------------------------------------------------
    async def start(self, lang: str):
        if lang not in config.LANGUAGES:
            lang = "es"
        if self.stt and lang == self.lang:
            return
        await self._interrupt()
        self.lang = lang
        await self._open_tts()
        if self.stt is None:
            self.stt = SttStream(SttOptions(target_language=lang), self.on_stt_event)
            await self.stt.connect()
            self.keepalive_task = asyncio.create_task(self._keepalive())
        else:
            # Language switched mid-conversation: re-steer STT without reconnecting.
            await self.stt.update(prompt=SttOptions(target_language=lang).prompt())
        self.history = []
        await self.log(f"session ready: target={config.LANGUAGES[lang][0]}, stt={config.STT_MODEL}, llm={config.LLM_MODEL}")

    async def _open_tts(self):
        name, tts_lang, voice = config.LANGUAGES[self.lang]
        for s in (self.tts_en, self.tts_target):
            if s:
                await s.close()
        # TTS language/voice are fixed per session, so one session per spoken language.
        self.tts_en = TtsSession(config.TUTOR_VOICE_EN or voice, "english")
        self.tts_target = TtsSession(voice, tts_lang)
        await asyncio.gather(self.tts_en.connect(), self.tts_target.connect())
        self.tts_failed = False

    async def audio(self, pcm: bytes):
        if self.stt:
            await self.stt.send_audio(pcm)

    async def close(self):
        await self._interrupt()
        if self.keepalive_task:
            self.keepalive_task.cancel()
        if self.stt:
            await self.stt.close()
        for s in (self.tts_en, self.tts_target):
            if s:
                await s.close()

    async def _keepalive(self):
        # TTS sessions close after 2 min idle; a tutoring session has long quiet stretches.
        while True:
            await asyncio.sleep(60)
            for s in (self.tts_en, self.tts_target):
                try:
                    await s.ws.send(json.dumps({"type": "KeepAlive"}))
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
            if self.held and self.hold_task and text.strip():
                self.hold_task.cancel()  # learner is still going; wait for their final
            if self._replying() and self._is_real_interruption(text):
                await self._interrupt(allow_merge=True)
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
        langs = [msg["language_code"]] if msg.get("language_code") else []
        await self._interrupt(allow_merge=True)
        merged = False
        if self.held:
            prev, self.held = self.held, None
            if self.hold_task:
                self.hold_task.cancel()
            text = f"{prev['text'].rstrip()} {text}"
            words = prev["words"] + words
            merged = True
            self.merge_from = None
            await self.log("held turn completed by continuation")
        elif self.merge_from:
            # STT ended the turn on a thinking pause ("How do I say... um... I'm lost?").
            # The tutor hadn't meaningfully answered yet, so answer the whole question once.
            prev, self.merge_from = self.merge_from, None
            text = f"{prev['text'].rstrip()} {text}"
            words = prev["words"] + words
            while self.history and self.history[-1]["role"] == "assistant":
                self.history.pop()
            if self.history and self.history[-1]["role"] == "user":
                self.history.pop()
            merged = True
            await self.log("merged continuation into previous turn")
        await self.send({"type": "user_turn", "text": text, "languages": langs, "merged": merged})
        self.last_turn = {"text": text, "words": words}
        if looks_incomplete(text):
            self.held = {"text": text, "words": words, "args": (msg["_recv"], speech_end, eot_ms)}
            self.hold_task = asyncio.create_task(self._release_hold())
            await self.log(f"holding up to {config.HOLD_S:.0f}s: turn looks unfinished")
            return
        self.reply_task = asyncio.create_task(self._reply(text, words, msg["_recv"], speech_end, eot_ms))

    async def _release_hold(self):
        await asyncio.sleep(config.HOLD_S)
        h, self.held = self.held, None
        if h:
            self.reply_task = asyncio.create_task(self._reply(h["text"], h["words"], *h["args"]))

    def _replying(self) -> bool:
        return self.reply_task is not None and not self.reply_task.done()

    @staticmethod
    def _is_real_interruption(text: str) -> bool:
        words = [w for w in re.findall(r"[\wÀ-ÿ'-]+", text.lower())]
        meaningful = [w for w in words if w not in config.BACKCHANNELS]
        return len(meaningful) >= config.BARGE_IN_MIN_WORDS

    async def _interrupt(self, allow_merge: bool = False):
        if self._replying():
            if allow_merge and self.last_turn and self.reply_audio_s < config.CONTINUATION_MAX_AUDIO_S:
                self.merge_from = self.last_turn
            self.reply_task.cancel()
            try:
                await self.reply_task
            except (asyncio.CancelledError, Exception):
                pass
        for s in (self.tts_en, self.tts_target):
            if s:
                await s.cancel()

    # ---- reply pipeline ------------------------------------------------------------
    async def _reply(self, text, words, turn_recv, speech_end, eot_ms):
        unclear = [f"{w['text']} ({w['confidence']:.2f})" for w in words if w.get("confidence", 1) < LOW_CONFIDENCE]
        user_content = text + (f"\n[speech recognition low-confidence words: {', '.join(unclear)}]" if unclear else "")
        self.history.append({"role": "user", "content": user_content})
        messages = [{"role": "system", "content": system_prompt(self.lang)}] + self.history[-12:]

        t_first_token = t_first_audio = None
        self.reply_audio_s = 0.0
        segmenter = Segmenter()
        raw_reply = ""
        # Each segment starts synthesizing as soon as it's parsed (so the target-language
        # session can prefetch while the English one is still talking); playback order is
        # preserved by the forwarder draining segments in sequence.
        pending: asyncio.Queue = asyncio.Queue()

        async def synth(seg):
            buf: asyncio.Queue = asyncio.Queue()
            session = self.tts_target if seg.is_target else self.tts_en

            async def run():
                try:
                    async for chunk in session.speak(seg.text):
                        buf.put_nowait(chunk)
                except Exception as e:
                    # e.g. the TTS socket dropped: tell the learner once, end this reply cleanly.
                    if not self.tts_failed:
                        self.tts_failed = True
                        await self.send({"type": "error", "text": f"TTS error: {e!r}"})
                finally:
                    buf.put_nowait(None)

            task = asyncio.create_task(run())
            return seg, buf, task

        async def forward():
            nonlocal t_first_audio
            while True:
                item = await pending.get()
                if item is None:
                    return
                seg, buf, task = item
                display = f"“{seg.text}”" if seg.is_target else seg.text
                await self.send({"type": "agent_delta", "text": display + " "})
                while (chunk := await buf.get()) is not None:
                    if t_first_audio is None:
                        t_first_audio = time.perf_counter()
                        await self._metrics(speech_end, turn_recv, t_first_token, t_first_audio, eot_ms)
                    await self.send({"type": "audio", "sample_rate": config.TTS_SAMPLE_RATE, "data": chunk})
                    self.reply_audio_s += len(chunk) * 3 / 4 / 2 / config.TTS_SAMPLE_RATE

        forwarder = asyncio.create_task(forward())
        tasks = []
        try:
            async for token in stream_tokens(messages):
                if t_first_token is None:
                    t_first_token = time.perf_counter()
                raw_reply += token
                for seg in segmenter.feed(token):
                    item = await synth(seg)
                    tasks.append(item[2])
                    pending.put_nowait(item)
            for seg in segmenter.flush():
                item = await synth(seg)
                tasks.append(item[2])
                pending.put_nowait(item)
            pending.put_nowait(None)
            await forwarder
        except asyncio.CancelledError:
            forwarder.cancel()
            for t in tasks:
                t.cancel()
            raw_reply += " [interrupted by learner]"
            raise
        except Exception as e:
            forwarder.cancel()
            await self.send({"type": "error", "text": str(e)})
        finally:
            self.history.append({"role": "assistant", "content": raw_reply})
            await self._after_reply(raw_reply)
            await self.send({"type": "agent_done", "text": raw_reply})

    async def _after_reply(self, raw_reply: str):
        """Feed what the tutor just said back into STT for the learner's next turn.

        The tutor just taught "Schmetterling"; the learner's next turn is very likely an
        attempt at it. Adding taught phrases as keyterms and the reply as agent_context
        is the single biggest accuracy lever for this use case, and it's free.
        """
        # Skip 1-2 letter spans ("r", "ch", "tu"): as keyterms they'd bias STT toward
        # fragments, and the docs advise against short common words.
        taught = [p.strip() for p in re.findall(r"<t>(.*?)</t>", raw_reply) if 2 < len(p.strip()) <= 50]
        for p in taught:
            if p not in self.keyterms:
                self.keyterms.append(p)
        self.keyterms = self.keyterms[-100:]
        plain = re.sub(r"</?t>", "", raw_reply)[-1750:]
        if self.stt and (taught or plain):
            await self.stt.update(agent_context=plain, keyterms_prompt=self.keyterms)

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
