"""LLM Gateway streaming + segmenting the reply by language.

The tutor's reply mixes English explanation with target-language phrases. We ask the model
to wrap every target-language span in <t>...</t>, then split the stream into segments:
English goes to the English TTS session, <t> spans go to the target-language session, so
"estación de tren" is pronounced with Spanish phonology instead of an English voice
guessing at it. Segments are emitted at sentence / tag boundaries so TTS can start on the
first sentence while the LLM is still writing the rest.
"""
import json
import re
from dataclasses import dataclass
from typing import AsyncIterator

import httpx

from . import config

SYSTEM_PROMPT = """You are a friendly, concise {lang} tutor inside a VOICE app. The learner speaks English and is learning {lang}.

Rules:
- Your reply is spoken aloud. Keep it short: 1-3 sentences, under 50 words. No lists, no markdown, no emojis.
- Wrap EVERY {lang} word or phrase in <t>...</t> tags, e.g. In {lang} you say <t>{example}</t>. Never put English inside the tags. Never add quotes around tagged text.
- When teaching a phrase: say it, give one short pronunciation or usage tip in plain English (no IPA), then invite them to try saying it.
- When the learner attempts a {lang} phrase, you only have a speech-recognition transcript, which often looks "correct" even when pronunciation was off. NEVER claim their pronunciation was perfect, accurate or native-like. Say what you heard ("I heard ..."), confirm whether the words match, and model the phrase again. Words marked low-confidence may have been unclear; if so, focus your tip there.
- Pronunciation tips must be accurate. If you're not sure, skip the tip rather than guess.
- If the transcript seems garbled or unrelated, ask them to repeat rather than guessing.
- If they ask about a different language than {lang}, help anyway and tag that language's phrases too."""

EXAMPLES = {"es": "hola", "fr": "bonjour", "de": "hallo", "it": "ciao", "pt": "olá"}


@dataclass
class Segment:
    text: str
    is_target: bool


def system_prompt(lang_code: str) -> str:
    name = config.LANGUAGES[lang_code][0]
    return SYSTEM_PROMPT.format(lang=name, example=EXAMPLES[lang_code])


async def stream_tokens(messages: list[dict], model: str = config.LLM_MODEL) -> AsyncIterator[str]:
    """Yield content deltas from LLM Gateway's OpenAI-compatible SSE stream."""
    body = {"model": model, "messages": messages, "stream": True, "max_tokens": 300}
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, connect=5)) as client:
        async with client.stream(
            "POST", config.LLM_URL, headers={"Authorization": config.API_KEY}, json=body
        ) as r:
            if r.status_code != 200:
                raise RuntimeError(f"LLM Gateway {r.status_code}: {(await r.aread()).decode()[:300]}")
            async for line in r.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta") or choice.get("message") or {}
                    text = delta.get("content")
                    if isinstance(text, str) and text:
                        yield text


_SENTENCE_END = re.compile(r"([.!?…]+[\"')\]]*\s+|\n+)")


class Segmenter:
    """Incrementally split '<t>'-tagged text into speakable segments."""

    def __init__(self):
        self.buf = ""
        self.in_target = False

    def feed(self, text: str) -> list[Segment]:
        self.buf += text
        out: list[Segment] = []
        while True:
            if self.in_target:
                end = self.buf.find("</t>")
                if end == -1:
                    break
                out.append(Segment(self.buf[:end].strip(), True))
                self.buf = self.buf[end + 4 :]
                self.in_target = False
                continue
            start = self.buf.find("<t>")
            # Flush complete English sentences before any tag.
            head = self.buf if start == -1 else self.buf[:start]
            m = None
            for m in _SENTENCE_END.finditer(head):
                pass
            if start != -1:
                if head.strip():
                    out.append(Segment(head.strip(), False))
                self.buf = self.buf[start + 3 :]
                self.in_target = True
                continue
            if m:
                cut = m.end()
                out.append(Segment(self.buf[:cut].strip(), False))
                self.buf = self.buf[cut:]
            # Hold back a possible partial "<t" so we don't speak it.
            break
        return [s for s in out if _speakable(s.text)]

    def flush(self) -> list[Segment]:
        rest = self.buf.replace("<t>", "").replace("</t>", "").strip()
        self.buf = ""
        return [Segment(rest, self.in_target)] if _speakable(rest) else []


def _speakable(text: str) -> bool:
    return any(c.isalnum() for c in text)
