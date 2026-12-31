// Browser client: streams mic PCM to our server, renders transcripts, plays TTS audio.
// Server protocol (JSON text frames; mic audio goes up as binary frames):
//   up:   {type:"start", target_language}  | binary PCM16 16kHz | {type:"stop"}
//   down: {type:"partial", text}
//         {type:"user_turn", text, languages}
//         {type:"agent_delta", text} / {type:"agent_done", text}
//         {type:"audio", sample_rate, data}   (base64 PCM16 mono)
//         {type:"metrics", eot_ms, llm_ms, tts_ms, total_ms}
//         {type:"barge_in"} / {type:"log", text} / {type:"error", text}

const $ = (id) => document.getElementById(id);
let ws, audioCtx, micStream, workletNode, live = false;
let agentEl = null;
let playHead = 0;          // AudioContext time at which the next TTS chunk should start
const playing = new Set(); // active sources, so barge-in can stop them

function log(text, cls) {
  const line = document.createElement("div");
  if (cls) line.className = cls;
  line.textContent = `${new Date().toISOString().slice(11, 23)}  ${text}`;
  $("log").prepend(line);
}

function addMsg(role, text, meta) {
  const el = document.createElement("div");
  el.className = `msg ${role}`;
  el.textContent = text;
  if (meta) {
    const m = document.createElement("span");
    m.className = "meta";
    m.textContent = meta;
    el.appendChild(m);
  }
  $("chat").appendChild(el);
  $("chat").scrollTop = $("chat").scrollHeight;
  return el;
}

function playPcm(b64, sampleRate) {
  const bytes = Uint8Array.from(atob(b64), (c) => c.charCodeAt(0));
  const pcm = new Int16Array(bytes.buffer, 0, Math.floor(bytes.length / 2));
  const buf = audioCtx.createBuffer(1, pcm.length, sampleRate);
  const ch = buf.getChannelData(0);
  for (let i = 0; i < pcm.length; i++) ch[i] = pcm[i] / 0x8000;
  const src = audioCtx.createBufferSource();
  src.buffer = buf;
  src.connect(audioCtx.destination);
  playHead = Math.max(playHead, audioCtx.currentTime + 0.02);
  src.start(playHead);
  playHead += buf.duration;
  playing.add(src);
  src.onended = () => playing.delete(src);
}

function stopPlayback() {
  playing.forEach((s) => { try { s.stop(); } catch {} });
  playing.clear();
  playHead = 0;
}

function onServerMessage(ev) {
  const msg = JSON.parse(ev.data);
  switch (msg.type) {
    case "partial":
      $("partial").textContent = msg.text;
      break;
    case "user_turn":
      $("partial").textContent = "";
      if (msg.merged) {
        // Agent treated this as a continuation of the previous turn: collapse the
        // fragment bubble and the tutor's abandoned reply into one question.
        const chat = $("chat");
        while (chat.lastChild && chat.lastChild.classList.contains("agent")) chat.lastChild.remove();
        if (chat.lastChild && chat.lastChild.classList.contains("user")) chat.lastChild.remove();
        log("continuation merged into previous turn");
      }
      addMsg("user", msg.text, msg.languages?.length ? `heard: ${msg.languages.join(", ")}` : "");
      $("m-lang").textContent = msg.languages?.join(", ") || "–";
      agentEl = null;
      break;
    case "agent_delta":
      if (!agentEl) agentEl = addMsg("agent", "");
      agentEl.textContent += msg.text;
      $("chat").scrollTop = $("chat").scrollHeight;
      break;
    case "agent_done":
      agentEl = null;
      break;
    case "audio":
      playPcm(msg.data, msg.sample_rate);
      break;
    case "barge_in":
      stopPlayback();
      log("barge-in: user started talking, agent audio stopped");
      break;
    case "metrics": {
      const f = (v) => (v == null ? "–" : `${Math.round(v)} ms`);
      $("m-eot").textContent = f(msg.eot_ms);
      $("m-llm").textContent = f(msg.llm_ms);
      $("m-tts").textContent = f(msg.tts_ms);
      $("m-total").innerHTML = `<b>${f(msg.total_ms)}</b>`;
      break;
    }
    case "log":
      log(msg.text);
      break;
    case "error":
      log(msg.text, "warn");
      $("status").textContent = "error — see log";
      break;
  }
}

async function start() {
  audioCtx = new AudioContext();
  await audioCtx.audioWorklet.addModule("/static/pcm-worklet.js");
  micStream = await navigator.mediaDevices.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
  });
  const source = audioCtx.createMediaStreamSource(micStream);
  workletNode = new AudioWorkletNode(audioCtx, "pcm-worklet");
  source.connect(workletNode);

  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.binaryType = "arraybuffer";
  ws.onopen = () => {
    ws.send(JSON.stringify({ type: "start", target_language: $("lang").value }));
    workletNode.port.onmessage = (e) => ws.readyState === 1 && ws.send(e.data);
    $("status").textContent = "listening…";
  };
  ws.onmessage = onServerMessage;
  ws.onclose = () => { if (live) stop(); };

  live = true;
  $("mic").textContent = "Stop";
  $("mic").classList.add("live");
}

function stop() {
  live = false;
  if (ws && ws.readyState === 1) ws.send(JSON.stringify({ type: "stop" }));
  ws && ws.close();
  micStream && micStream.getTracks().forEach((t) => t.stop());
  stopPlayback();
  audioCtx && audioCtx.close();
  $("mic").textContent = "Start talking";
  $("mic").classList.remove("live");
  $("status").textContent = "idle";
}

$("mic").onclick = () => (live ? stop() : start().catch((e) => log(String(e), "warn")));
$("lang").onchange = () => {
  if (live && ws.readyState === 1) ws.send(JSON.stringify({ type: "start", target_language: $("lang").value }));
};
