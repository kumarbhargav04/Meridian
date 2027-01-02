import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  Pcm16Player,
  Pcm16StreamEncoder,
  VoiceAudioCapture,
  base64ToBytes,
  floatsToPcm16Base64,
  pcm16Base64ToFloat32,
} from './audio';

describe('voice audio helpers', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('converts float samples to base64 PCM16 and back', () => {
    const samples = new Float32Array([0, 0.5, -0.5, 1, -1, 2, -2]);
    const encoded = floatsToPcm16Base64(samples);
    expect(base64ToBytes(encoded)).toHaveLength(samples.length * 2);
    const decoded = pcm16Base64ToFloat32(encoded);
    expect(decoded).toHaveLength(samples.length);
    expect(decoded[0]).toBeCloseTo(0, 4);
    expect(decoded[1]).toBeCloseTo(0.5, 3);
    expect(decoded[2]).toBeCloseTo(-0.5, 3);
    expect(decoded[3]).toBeCloseTo(1, 3);
    expect(decoded[4]).toBeCloseTo(-1, 3);
    // clipping prevents wraparound
    expect(decoded[5]).toBeCloseTo(1, 3);
    expect(decoded[6]).toBeCloseTo(-1, 3);
  });

  it('resamples 48 kHz audio to 16 kHz and preserves phase across chunks', () => {
    const source = new Float32Array(48);
    for (let i = 0; i < source.length; i += 1) source[i] = Math.sin((i / 48) * Math.PI * 2);
    const whole = new Pcm16StreamEncoder(48000, 16000);
    const wholeBytes = base64ToBytes(whole.encode(source));
    expect(wholeBytes).toHaveLength(16 * 2);

    const chunked = new Pcm16StreamEncoder(48000, 16000);
    const first = base64ToBytes(chunked.encode(source.subarray(0, 20)));
    const second = base64ToBytes(chunked.encode(source.subarray(20)));
    const joined = new Uint8Array(first.length + second.length);
    joined.set(first, 0);
    joined.set(second, first.length);
    expect(Array.from(joined)).toEqual(Array.from(wholeBytes));
  });

  it('upsamples 8 kHz audio to 16 kHz', () => {
    const encoder = new Pcm16StreamEncoder(8000, 16000);
    const bytes = base64ToBytes(encoder.encode(new Float32Array([0, 0.5, -0.5, 0.25])));
    expect(bytes.length).toBe(8 * 2);
    expect(encoder.encode(new Float32Array(0))).toBe('');
    expect(() => new Pcm16StreamEncoder(0, 16000)).toThrow();
  });

  it('captures through AudioWorklet and stops every resource', async () => {
    const worklets: Array<{ port: { onmessage: ((event: MessageEvent) => void) | null } }> = [];
    class FakeWorklet {
      port: { onmessage: ((event: MessageEvent) => void) | null } = { onmessage: null };
      constructor() {
        worklets.push(this);
      }
      connect() {
        return this;
      }
      disconnect() {}
    }
    const trackStop = vi.fn();
    Object.defineProperty(navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({ getTracks: () => [{ stop: trackStop }] }),
      },
    });
    const addModule = vi.fn().mockResolvedValue(undefined);
    const close = vi.fn().mockResolvedValue(undefined);
    const connect = vi.fn();
    class FakeContext {
      sampleRate = 16000;
      destination = {};
      audioWorklet = { addModule };
      resume = vi.fn().mockResolvedValue(undefined);
      close = close;
      createMediaStreamSource() {
        return { connect, disconnect: vi.fn() };
      }
      createGain() {
        return { gain: { value: 1 }, connect, disconnect: vi.fn() };
      }
    }
    vi.stubGlobal('AudioContext', FakeContext);
    vi.stubGlobal('AudioWorkletNode', FakeWorklet);

    const chunks: string[] = [];
    const capture = new VoiceAudioCapture();
    await capture.start({ onChunk: (chunk) => chunks.push(chunk) });
    expect(capture.isActive).toBe(true);
    expect(addModule).toHaveBeenCalledWith('/voice-worklet.js');
    worklets[0].port.onmessage?.({ data: new Float32Array(512).fill(0.5) } as MessageEvent);
    expect(chunks).toHaveLength(1);
    expect(chunks[0].length).toBeGreaterThan(0);
    await capture.stop();
    expect(capture.isActive).toBe(false);
    expect(trackStop).toHaveBeenCalled();
    expect(close).toHaveBeenCalled();
    // stopping twice is safe
    await capture.stop();
  });

  it('reports a clear error when no microphone API exists', async () => {
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: undefined });
    const capture = new VoiceAudioCapture();
    await expect(capture.start({ onChunk: () => undefined })).rejects.toThrow(
      /Microphone capture is not available/,
    );
  });

  it('plays and stops synthesized PCM16 via Web Audio', async () => {
    const sources: FakeSource[] = [];
    const close = vi.fn().mockResolvedValue(undefined);
    class FakeContext {
      destination = {};
      resume = vi.fn().mockResolvedValue(undefined);
      close = close;
      createBuffer(_c: number, length: number, rate: number) {
        const data = new Float32Array(length);
        return {
          copyToChannel: (src: Float32Array) => data.set(src),
          length,
          rate,
          getChannelData: () => data,
        };
      }
      createBufferSource() {
        const source: FakeSource = {
          buffer: null,
          onended: null,
          connect: vi.fn(),
          disconnect: vi.fn(),
          start: vi.fn(),
          stop: vi.fn(() => source.onended?.()),
        };
        sources.push(source);
        return source;
      }
    }
    vi.stubGlobal('AudioContext', FakeContext);
    const player = new Pcm16Player();
    const pcm = floatsToPcm16Base64(new Float32Array([0.1, 0.2, 0.3, 0.4]));
    const playing = player.play(pcm, 16000);
    expect(player.isPlaying).toBe(true);
    await Promise.resolve();
    await Promise.resolve();
    expect(sources[0].start).toHaveBeenCalled();
    expect(sources[0].buffer).toBeTruthy();
    player.stop();
    await playing;
    expect(player.isPlaying).toBe(false);
    expect(sources[0].stop).toHaveBeenCalled();
    expect(close).toHaveBeenCalled();

    const empty = player.play('', 16000);
    await expect(empty).resolves.toBeUndefined();
    expect(player.isPlaying).toBe(false);
  });
});

interface FakeSource {
  buffer: unknown;
  onended: (() => void) | null;
  connect: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
  start: ReturnType<typeof vi.fn>;
  stop: ReturnType<typeof vi.fn>;
}
