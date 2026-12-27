// talk_mic.js — runs in the audio thread: microphone in, 16-bit pieces of 20 ms
// at the rate of the engine out. Every sample counts (averages, not picks), or
// hiss above the new rate would fold into the voice.
class TalkMic extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const rate = options.processorOptions.rate;
    this.step = sampleRate / rate;
    this.piece = new Int16Array(Math.round(rate / 50));
    this.filled = this.passed = this.sum = this.count = this.last = 0;
  }

  process(inputs) {
    for (const x of inputs[0][0] || []) {
      this.sum += x;
      this.count++;
      this.passed++;
      while (this.passed >= this.step) {
        if (this.count) this.last = Math.max(-1, Math.min(1, this.sum / this.count));
        this.passed -= this.step;
        this.sum = this.count = 0;
        this.piece[this.filled++] = this.last * 32767;
        if (this.filled === this.piece.length) {
          this.port.postMessage(this.piece.slice());
          this.filled = 0;
        }
      }
    }
    return true;
  }
}
registerProcessor('talk-mic', TalkMic);
