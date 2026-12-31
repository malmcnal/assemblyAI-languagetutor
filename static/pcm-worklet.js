// Captures mic audio, downsamples to 16 kHz mono, and posts 50 ms PCM16 frames.
// AssemblyAI streaming wants 16-bit little-endian PCM; 50 ms chunks keep latency low
// without flooding the socket.
class PCMWorklet extends AudioWorkletProcessor {
  constructor() {
    super();
    this.targetRate = 16000;
    this.ratio = sampleRate / this.targetRate;
    this.frameSamples = this.targetRate * 0.05; // 800 samples = 50 ms
    this.buffer = new Int16Array(this.frameSamples);
    this.offset = 0;
    this.pos = 0; // fractional read position for resampling
  }

  process(inputs) {
    const input = inputs[0] && inputs[0][0];
    if (!input) return true;

    // Simple linear-interpolation resampler; good enough for speech.
    while (this.pos < input.length - 1) {
      const i = Math.floor(this.pos);
      const frac = this.pos - i;
      const s = input[i] * (1 - frac) + input[i + 1] * frac;
      this.buffer[this.offset++] = Math.max(-1, Math.min(1, s)) * 0x7fff;
      if (this.offset === this.frameSamples) {
        this.port.postMessage(this.buffer.buffer.slice(0));
        this.offset = 0;
      }
      this.pos += this.ratio;
    }
    this.pos -= input.length;
    return true;
  }
}

registerProcessor("pcm-worklet", PCMWorklet);
