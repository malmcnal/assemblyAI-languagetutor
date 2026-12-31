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
- Wrap EVERY {lang} word or phrase in <t>...</t> tags, e.g. In {lang} you say <t>{example}</t>. Never put English inside the tags. Never add quotes around tagged text. Tag whole words or phrases only, never a single letter or sound; describe sounds in plain English instead.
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
    """Incrementally split '<t>'-tagged text into speakable segments.

    A tagged span is only routed to the target-language voice once its closing tag has
    arrived, because a single tagged letter ("the <t>r</t> in perro") is a letter being
    talked about, not a phrase being taught. The model tags them despite the prompt, and
    the target-language voice reads them out as letter names mid-sentence ("erre"), so
    they're folded back into the English text. Two-letter spans are left alone: too many
    real words are that short (tu, je, ja, wo, sí). Digraphs like <t>ch</t> still get
    through; the prompt rule is the only defence there.
    """

    def __init__(self):
        self.buf = ""

    def feed(self, text: str) -> list[Segment]:
        self.buf += text
        out: list[Segment] = []
        while True:
            start = self.buf.find("<t>")
            if start != -1:
                end = self.buf.find("</t>", start)
                if end == -1:
                    # Waiting for the span to close: speak complete English sentences meanwhile.
                    out += self._sentences(start)
                    break
                inner = self.buf[start + 3 : end]
                if is_letter(inner):
                    self.buf = self.buf[:start] + inner + self.buf[end + 4 :]
                    continue
                head = self.buf[:start]
                if head.strip():
                    out.append(Segment(head.strip(), False))
                out.append(Segment(inner.strip(), True))
                self.buf = self.buf[end + 4 :]
                continue
            # Hold back a possible partial "<t" so we don't speak it.
            out += self._sentences(len(self.buf))
            break
        return [s for s in out if _speakable(s.text)]

    def _sentences(self, limit: int) -> list[Segment]:
        """Emit complete English sentences from buf[:limit]."""
        m = None
        for m in _SENTENCE_END.finditer(self.buf[:limit]):
            pass
        if not m:
            return []
        head, self.buf = self.buf[: m.end()], self.buf[m.end() :]
        return [Segment(head.strip(), False)]

    def flush(self) -> list[Segment]:
        out: list[Segment] = []
        start = self.buf.find("<t>")
        if start != -1:  # unclosed span at the end of the reply
            head, inner = self.buf[:start], self.buf[start + 3 :].replace("</t>", "")
            if not is_letter(inner):
                out = [Segment(head.strip(), False), Segment(inner.strip(), True)]
            else:
                out = [Segment((head + inner).strip(), False)]
        else:
            out = [Segment(self.buf.replace("</t>", "").strip(), False)]
        self.buf = ""
        return [s for s in out if _speakable(s.text)]


def is_letter(text: str) -> bool:
    """A tagged span that's a single letter, spoken as part of the English instead."""
    return sum(c.isalnum() for c in text) <= 1


def _speakable(text: str) -> bool:
    return any(c.isalnum() for c in text)
