/* AudioWorklet processor that streams mono microphone frames to the main thread. */
class MeridianVoiceCaptureProcessor extends AudioWorkletProcessor {
  constructor() {
    super();
    this.frame = new Float32Array(1024);
    this.offset = 0;
  }

  process(inputs) {
    const channel = inputs[0] && inputs[0][0];
    if (!channel || channel.length === 0) {
      return true;
    }
    let read = 0;
    while (read < channel.length) {
      const space = this.frame.length - this.offset;
      const take = Math.min(space, channel.length - read);
      this.frame.set(channel.subarray(read, read + take), this.offset);
      this.offset += take;
      read += take;
      if (this.offset === this.frame.length) {
        this.port.postMessage(this.frame.slice(0));
        this.offset = 0;
      }
    }
    return true;
  }
}

registerProcessor('meridian-voice-capture', MeridianVoiceCaptureProcessor);
