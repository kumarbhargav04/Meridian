/* Browser-side voice audio helpers: PCM16 conversion, microphone capture and playback.
 *
 * Audio stays in memory: microphone samples are converted to 16 kHz mono PCM16 and sent
 * over the WebSocket as base64; synthesized PCM16 is decoded into an AudioBuffer. Nothing
 * is written to localStorage, IndexedDB or the network besides the same-origin WebSocket.
 */

export const TARGET_VOICE_RATE = 16000;

function bytesToBase64(bytes: Uint8Array): string {
  let binary = '';
  const chunk = 0x8000;
  for (let i = 0; i < bytes.length; i += chunk) {
    binary += String.fromCharCode(...bytes.subarray(i, i + chunk));
  }
  return btoa(binary);
}

export function base64ToBytes(encoded: string): Uint8Array {
  const binary = atob(encoded);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i += 1) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes;
}

/** Convert linear float samples in [-1, 1] to base64 little-endian signed PCM16. */
export function floatsToPcm16Base64(samples: Float32Array): string {
  const bytes = new Uint8Array(samples.length * 2);
  const view = new DataView(bytes.buffer);
  for (let i = 0; i < samples.length; i += 1) {
    const clamped = Math.max(-1, Math.min(1, samples[i]));
    const value = Math.round(clamped < 0 ? clamped * 32768 : clamped * 32767);
    view.setInt16(i * 2, value, true);
  }
  return bytesToBase64(bytes);
}

/** Decode base64 little-endian signed PCM16 into float samples in [-1, 1]. */
export function pcm16Base64ToFloat32(encoded: string): Float32Array {
  const bytes = base64ToBytes(encoded);
  const sampleCount = Math.floor(bytes.length / 2);
  const out = new Float32Array(sampleCount);
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  for (let i = 0; i < sampleCount; i += 1) {
    out[i] = view.getInt16(i * 2, true) / 32768;
  }
  return out;
}

/**
 * Streaming linear resampler that emits base64 PCM16 chunks at the target rate while
 * preserving phase across arbitrary input frame sizes.
 */
export class Pcm16StreamEncoder {
  private readonly ratio: number;
  private position = 0;

  constructor(
    readonly sourceRate: number,
    readonly targetRate: number = TARGET_VOICE_RATE,
  ) {
    if (!(sourceRate > 0) || !(targetRate > 0)) {
      throw new Error('Sample rates must be positive.');
    }
    this.ratio = sourceRate / targetRate;
  }

  reset(): void {
    this.position = 0;
  }

  encode(samples: Float32Array): string {
    if (samples.length === 0) return '';
    const out: number[] = [];
    let i = this.position;
    const lastIndex = samples.length - 1;
    while (i < samples.length) {
      const lower = Math.floor(i);
      const upper = Math.min(lower + 1, lastIndex);
      const fraction = i - lower;
      const value = samples[lower] + (samples[upper] - samples[lower]) * fraction;
      out.push(value);
      i += this.ratio;
    }
    this.position = i - samples.length;
    return floatsToPcm16Base64(Float32Array.from(out));
  }
}

type AudioContextCtor = new (options?: AudioContextOptions) => AudioContext;

function resolveAudioContext(): AudioContextCtor {
  const candidate =
    window.AudioContext ??
    (window as unknown as { webkitAudioContext?: AudioContextCtor }).webkitAudioContext;
  if (!candidate) {
    throw new Error('Web Audio is not available in this browser.');
  }
  return candidate;
}

export interface CaptureCallbacks {
  onChunk: (pcmBase64: string) => void;
  onError?: (message: string) => void;
}

/** Captures microphone audio and emits 16 kHz mono PCM16 base64 chunks. */
export class VoiceAudioCapture {
  private stream: MediaStream | null = null;
  private context: AudioContext | null = null;
  private source: MediaStreamAudioSourceNode | null = null;
  private node: AudioWorkletNode | ScriptProcessorNode | null = null;
  private sink: GainNode | null = null;
  private active = false;
  private generation = 0;

  get isActive(): boolean {
    return this.active;
  }

  async start(callbacks: CaptureCallbacks): Promise<void> {
    if (this.active) return;
    if (!navigator.mediaDevices?.getUserMedia) {
      throw new Error('Microphone capture is not available in this browser.');
    }
    const generation = ++this.generation;
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          channelCount: 1,
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
        video: false,
      });
    } catch (err) {
      const name = err instanceof Error ? err.name : '';
      if (name === 'NotAllowedError' || name === 'SecurityError') {
        throw new Error('Microphone permission was denied. Allow microphone access and try again.');
      }
      if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
        throw new Error('No microphone was found on this device.');
      }
      throw new Error('Could not open the microphone for voice capture.');
    }
    this.stream = stream;

    try {
      const Ctor = resolveAudioContext();
      const context = new Ctor();
      this.context = context;
      if (typeof context.resume === 'function') {
        await context.resume();
      }
      const source = context.createMediaStreamSource(stream);
      this.source = source;
      const sink = context.createGain();
      sink.gain.value = 0;
      sink.connect(context.destination);
      this.sink = sink;
      const encoder = new Pcm16StreamEncoder(context.sampleRate, TARGET_VOICE_RATE);

      const emit = (samples: Float32Array) => {
        if (!this.active || generation !== this.generation) return;
        const encoded = encoder.encode(samples);
        if (encoded) callbacks.onChunk(encoded);
      };

      if (context.audioWorklet && typeof AudioWorkletNode !== 'undefined') {
        await context.audioWorklet.addModule('/voice-worklet.js');
        const worklet = new AudioWorkletNode(context, 'meridian-voice-capture');
        worklet.port.onmessage = (event: MessageEvent) => {
          const data: unknown = event.data;
          if (data instanceof Float32Array) {
            emit(data);
          } else if (data && typeof data === 'object' && 'length' in data) {
            emit(Float32Array.from(data as ArrayLike<number>));
          }
        };
        source.connect(worklet);
        worklet.connect(sink);
        this.node = worklet;
      } else {
        // Broad fallback for browsers without AudioWorklet support.
        const processor = context.createScriptProcessor(4096, 1, 1);
        processor.onaudioprocess = (event: AudioProcessingEvent) => {
          emit(event.inputBuffer.getChannelData(0).slice());
        };
        source.connect(processor);
        processor.connect(sink);
        this.node = processor;
      }
      if (generation !== this.generation) {
        await this.stop();
        return;
      }
      this.active = true;
    } catch (err) {
      await this.stop();
      if (err instanceof Error) throw err;
      throw new Error('Could not start microphone capture.');
    }
  }

  async stop(): Promise<void> {
    this.active = false;
    this.generation += 1;
    if (this.node) {
      if ('port' in this.node) {
        this.node.port.onmessage = null;
      } else {
        this.node.onaudioprocess = null;
      }
      try {
        this.node.disconnect();
      } catch {
        // already disconnected
      }
    }
    if (this.source) {
      try {
        this.source.disconnect();
      } catch {
        // already disconnected
      }
    }
    if (this.sink) {
      try {
        this.sink.disconnect();
      } catch {
        // already disconnected
      }
    }
    if (this.stream) {
      for (const track of this.stream.getTracks()) {
        track.stop();
      }
    }
    if (this.context) {
      try {
        await this.context.close();
      } catch {
        // context already closed
      }
    }
    this.node = null;
    this.source = null;
    this.sink = null;
    this.context = null;
    this.stream = null;
  }
}

/** Plays in-memory PCM16 audio through the Web Audio API. */
export class Pcm16Player {
  private context: AudioContext | null = null;
  private source: AudioBufferSourceNode | null = null;
  private finishActive: (() => void) | null = null;

  get isPlaying(): boolean {
    return this.finishActive !== null;
  }

  play(pcmBase64: string, sampleRate = TARGET_VOICE_RATE): Promise<void> {
    this.stop();
    const decoded = pcm16Base64ToFloat32(pcmBase64);
    if (decoded.length === 0) {
      return Promise.resolve();
    }
    const samples = new Float32Array(decoded.length);
    samples.set(decoded);
    const Ctor = resolveAudioContext();
    const context = new Ctor();
    this.context = context;
    const buffer = context.createBuffer(1, samples.length, sampleRate);
    buffer.copyToChannel(samples, 0);
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    this.source = source;

    return new Promise<void>((resolve) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        if (this.finishActive === finish) this.finishActive = null;
        this.cleanup();
        resolve();
      };
      this.finishActive = finish;
      source.onended = finish;
      const begin = async () => {
        if (typeof context.resume === 'function') {
          await context.resume();
        }
        source.start();
      };
      void begin().catch(() => {
        finish();
      });
    });
  }

  stop(): void {
    const finish = this.finishActive;
    this.finishActive = null;
    if (this.source) {
      try {
        this.source.onended = null;
        this.source.stop();
      } catch {
        // not started or already stopped
      }
    }
    this.cleanup();
    if (finish) finish();
  }

  private cleanup(): void {
    if (this.source) {
      try {
        this.source.disconnect();
      } catch {
        // already disconnected
      }
    }
    this.source = null;
    if (this.context) {
      const context = this.context;
      this.context = null;
      try {
        void Promise.resolve(context.close()).catch(() => undefined);
      } catch {
        // already closed
      }
    }
  }
}
