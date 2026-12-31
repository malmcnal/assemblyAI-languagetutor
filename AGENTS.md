# Notes for coding agents

Before writing AssemblyAI code, read https://www.assemblyai.com/docs/agent-instructions.md
and https://www.assemblyai.com/docs/llms.txt. The API has changed — do not rely on
memorized parameter names.

The AssemblyAI docs MCP server is configured in `.mcp.json` (https://www.assemblyai.com/docs/mcp).

House rules for this repo:
- STT, LLM and TTS are called directly (Streaming STT v3, LLM Gateway, Streaming TTS). Do not use the Voice Agent API: the point of this reference build is that each stage can be measured and tuned on its own.
- The API key stays server-side. The browser only talks to our FastAPI WebSocket.
- Always send `Terminate` when closing an STT or TTS session; abandoned sockets keep billing.
- `server/config.py` is the single source of truth for tunables.
