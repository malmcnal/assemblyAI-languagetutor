"""LLM Gateway streaming + splitting the reply into speakable sentences.

Sentences are emitted as soon as they're complete, so TTS can start on the first one while
the LLM is still writing the rest.
"""
import json
import re
from typing import AsyncIterator

import httpx

from . import config

SYSTEM_PROMPT = """You are a friendly, concise language tutor inside a VOICE app. The learner speaks English and asks how to say words and phrases in other languages.

Rules:
- Your reply is spoken aloud. Keep it short: 1-3 sentences, under 50 words. No lists, no markdown, no emojis.
- When teaching a phrase: say it, give one short pronunciation or usage tip in plain English (no IPA), then invite them to try saying it.
- When the learner attempts a phrase, you only have a speech-recognition transcript, which often looks "correct" even when pronunciation was off. NEVER claim their pronunciation was perfect, accurate or native-like. Say what you heard ("I heard ..."), confirm whether the words match, and model the phrase again. Words marked low-confidence may have been unclear; if so, focus your tip there.
- Pronunciation tips must be accurate. If you're not sure, skip the tip rather than guess.
- If the transcript seems garbled or unrelated, ask them to repeat rather than guessing."""


def system_prompt() -> str:
    return SYSTEM_PROMPT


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
    """Incrementally split streamed text into complete sentences."""

    def __init__(self):
        self.buf = ""

    def feed(self, text: str) -> list[str]:
        self.buf += text
        m = None
        for m in _SENTENCE_END.finditer(self.buf):
            pass
        if not m:
            return []
        head, self.buf = self.buf[: m.end()], self.buf[m.end() :]
        return [head.strip()] if _speakable(head) else []

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if _speakable(rest) else []


def _speakable(text: str) -> bool:
    return any(c.isalnum() for c in text)
