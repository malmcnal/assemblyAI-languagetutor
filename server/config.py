"""All tunables live here so every part of the agent shares one source of truth."""
import os

from dotenv import load_dotenv

load_dotenv()

API_KEY = os.environ.get("ASSEMBLYAI_API_KEY", "")

STT_URL = os.environ.get("AAI_STT_URL", "wss://streaming.assemblyai.com/v3/ws")
TTS_URL = os.environ.get("AAI_TTS_URL", "wss://tts.us.assemblyai.com/v1/ws")
LLM_URL = os.environ.get("AAI_LLM_URL", "https://llmgw.us.assemblyai.com/v1/chat/completions")

STT_MODEL = os.environ.get("STT_MODEL", "assemblyai-stt-3-7-realtime-agent")
LLM_MODEL = os.environ.get("LLM_MODEL", "gemma-4-31b")
TTS_VOICE = os.environ.get("TTS_VOICE", "aai-montgomery")
TTS_SAMPLE_RATE = 24000

# Turn detection: start from the balanced preset (unset = use the preset's silences).
STT_MODE = os.environ.get("STT_MODE", "balanced")
MIN_TURN_SILENCE_MS = int(os.environ["MIN_TURN_SILENCE_MS"]) if os.environ.get("MIN_TURN_SILENCE_MS") else None
MAX_TURN_SILENCE_MS = int(os.environ["MAX_TURN_SILENCE_MS"]) if os.environ.get("MAX_TURN_SILENCE_MS") else None

# Barge-in: a partial transcript with at least this many words stops the agent mid-reply.
BARGE_IN_MIN_WORDS = 2
