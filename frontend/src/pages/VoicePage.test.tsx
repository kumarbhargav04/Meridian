import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { VoicePage } from './VoicePage';
import { jsonResponse, sampleTask, voiceStatus } from '../test/fixtures';
import type { VoiceStatusResponse } from '../api/client';

class FakeWebSocket {
  static instances: FakeWebSocket[] = [];
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSING = 2;
  static CLOSED = 3;
  url: string;
  readyState = 0;
  sent: string[] = [];
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;
  onclose: ((event: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  close() {
    if (this.readyState === FakeWebSocket.CLOSED) return;
    this.readyState = FakeWebSocket.CLOSED;
    this.onclose?.({} as CloseEvent);
  }

  open() {
    this.readyState = FakeWebSocket.OPEN;
    this.onopen?.({} as Event);
  }

  receive(payload: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(payload) } as MessageEvent);
  }

  messages(): Array<Record<string, unknown>> {
    return this.sent.map((entry) => JSON.parse(entry) as Record<string, unknown>);
  }
}

class FakeAudioWorkletNode {
  static instances: FakeAudioWorkletNode[] = [];
  port: { onmessage: ((event: MessageEvent) => void) | null } = { onmessage: null };

  constructor(
    public context: unknown,
    public name: string,
  ) {
    FakeAudioWorkletNode.instances.push(this);
  }

  connect() {
    return this;
  }

  disconnect() {
    // no-op
  }

  emit(samples: Float32Array) {
    this.port.onmessage?.({ data: samples } as MessageEvent);
  }
}

interface FakeSource {
  buffer: unknown;
  onended: (() => void) | null;
  connect: ReturnType<typeof vi.fn>;
  disconnect: ReturnType<typeof vi.fn>;
  start: ReturnType<typeof vi.fn>;
  stop: ReturnType<typeof vi.fn>;
}

class FakeAudioContext {
  static instances: FakeAudioContext[] = [];
  static sources: FakeSource[] = [];
  sampleRate = 16000;
  destination = {};
  audioWorklet = { addModule: vi.fn().mockResolvedValue(undefined) };
  resume = vi.fn().mockResolvedValue(undefined);
  close = vi.fn().mockResolvedValue(undefined);

  constructor() {
    FakeAudioContext.instances.push(this);
  }

  createMediaStreamSource() {
    return { connect: vi.fn(), disconnect: vi.fn() };
  }

  createGain() {
    return { gain: { value: 1 }, connect: vi.fn(), disconnect: vi.fn() };
  }

  createBuffer(_channels: number, length: number, rate: number) {
    const data = new Float32Array(length);
    return {
      length,
      sampleRate: rate,
      duration: length / rate,
      copyToChannel: vi.fn((source: Float32Array) => data.set(source)),
      getChannelData: () => data,
    };
  }

  createBufferSource(): FakeSource {
    const source: FakeSource = {
      buffer: null,
      onended: null,
      connect: vi.fn(),
      disconnect: vi.fn(),
      start: vi.fn(),
      stop: vi.fn(() => {
        source.onended?.();
      }),
    };
    FakeAudioContext.sources.push(source);
    return source;
  }
}

let getUserMediaMock: ReturnType<typeof vi.fn>;
let trackStopMock: ReturnType<typeof vi.fn>;

function installAudioMocks() {
  trackStopMock = vi.fn();
  const stream = { getTracks: () => [{ stop: trackStopMock }] };
  getUserMediaMock = vi.fn().mockResolvedValue(stream);
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: getUserMediaMock },
  });
  vi.stubGlobal('AudioContext', FakeAudioContext);
  vi.stubGlobal('AudioWorkletNode', FakeAudioWorkletNode);
  vi.stubGlobal('WebSocket', FakeWebSocket);
}

let deferredSynthResolvers: Array<() => void> = [];

function installFetch(
  options: { status?: VoiceStatusResponse; synthError?: boolean; deferredSynth?: boolean } = {},
) {
  const status = options.status ?? voiceStatus;
  const fetchMock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url === '/api/voice/status') return Promise.resolve(jsonResponse(status));
    if (url.startsWith('/api/tasks?')) {
      return Promise.resolve(jsonResponse({ tasks: [sampleTask], counts: { total: 1 } }));
    }
    if (url === '/api/voice/synthesize') {
      if (options.synthError) {
        return Promise.resolve(
          jsonResponse({ error: { code: 'tts_failed', message: 'TTS provider failed.' } }, 502),
        );
      }
      const body = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : {};
      const response = jsonResponse({
        text: body.text,
        language: body.language,
        provider: 'moonshine_tts',
        sample_rate: 16000,
        audio_format: 'pcm_s16le',
        pcm_base64: 'AQACAA==',
        duration_ms: 1,
        latency_ms: 5,
        processing_location: 'local',
        fallback_used: false,
        segments: [
          {
            language: body.language,
            text: body.text,
            provider: 'moonshine_tts',
            latency_ms: 5,
            sample_rate: 16000,
            duration_ms: 1,
          },
        ],
      });
      if (options.deferredSynth) {
        return new Promise<Response>((resolve, reject) => {
          const signal = init?.signal;
          const onAbort = () => reject(new DOMException('The request was aborted.', 'AbortError'));
          if (signal?.aborted) {
            onAbort();
            return;
          }
          signal?.addEventListener('abort', onAbort, { once: true });
          deferredSynthResolvers.push(() => {
            signal?.removeEventListener('abort', onAbort);
            resolve(response);
          });
        });
      }
      return Promise.resolve(response);
    }
    return Promise.resolve(jsonResponse({ error: { message: 'not found' } }, 404));
  });
  vi.stubGlobal('fetch', fetchMock);
  return fetchMock;
}

function readySession(ws: FakeWebSocket, overrides: Record<string, unknown> = {}) {
  ws.open();
  act(() => {
    ws.receive({
      type: 'session.ready',
      session_id: 'session-1',
      mode: 'ptt',
      language: 'en',
      task_id: null,
      stt_route: ['tinyasr', 'faster_whisper'],
      tts_route: ['en'],
      remote_processing: false,
      disclosure: 'Voice is processed locally on this machine.',
      raw_audio_stored: false,
      limits: { max_utterance_seconds: 30, interim_interval_ms: 1200 },
      ...overrides,
    });
    ws.receive({ type: 'status', status: 'idle', muted: false, listening: false });
  });
}

async function connectVoice(): Promise<FakeWebSocket> {
  render(<VoicePage />);
  const connectButton = await screen.findByRole('button', { name: 'Connect voice session' });
  await waitFor(() => expect(connectButton).not.toBeDisabled());
  await userEvent.click(connectButton);
  expect(FakeWebSocket.instances).toHaveLength(1);
  const ws = FakeWebSocket.instances[0];
  readySession(ws);
  expect(await screen.findByRole('button', { name: 'Disconnect' })).toBeInTheDocument();
  return ws;
}

describe('VoicePage', () => {
  beforeEach(() => {
    window.localStorage.clear();
    FakeWebSocket.instances = [];
    FakeAudioWorkletNode.instances = [];
    FakeAudioContext.instances = [];
    FakeAudioContext.sources = [];
    deferredSynthResolvers = [];
    installAudioMocks();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    Object.defineProperty(navigator, 'mediaDevices', { configurable: true, value: undefined });
  });

  it('renders real status, providers, licences and local disclosure', async () => {
    const fetchMock = installFetch();
    render(<VoicePage />);
    expect(await screen.findByText('Telegram TinyASR')).toBeInTheDocument();
    expect(screen.getByText('Moonshine TTS')).toBeInTheDocument();
    expect(screen.getByText('Piper Telugu')).toBeInTheDocument();
    expect(screen.getByText(/Engine\/models Apache-2\.0/)).toBeInTheDocument();
    expect(screen.getByText(/te_IN-venkatesh-medium CC-BY-4\.0/)).toBeInTheDocument();
    expect(screen.getByText(/Silero VAD \(MIT\)/)).toBeInTheDocument();
    expect(screen.getAllByText(/Voice is processed locally/i).length).toBeGreaterThan(0);
    expect(screen.getAllByText('Local processing').length).toBeGreaterThan(0);
    expect(screen.getByText(/EN \[tinyasr → faster_whisper\]/)).toBeInTheDocument();
    expect(screen.getByText(/TE \[piper_te\]/)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledWith('/api/voice/status', expect.anything());
    // Refresh works and hits the real endpoint again.
    const callsBefore = fetchMock.mock.calls.filter((call) => String(call[0]) === '/api/voice/status').length;
    await userEvent.click(screen.getByRole('button', { name: 'Refresh status' }));
    await waitFor(() => {
      const callsAfter = fetchMock.mock.calls.filter((call) => String(call[0]) === '/api/voice/status').length;
      expect(callsAfter).toBe(callsBefore + 1);
    });
  });

  it('discloses remote processing clearly', async () => {
    installFetch({
      status: {
        ...voiceStatus,
        processing_location: 'remote',
        remote_processing: true,
        remote_processing_possible: true,
        disclosure:
          'Remote processing is configured for at least one active voice provider: audio or text leaves this machine for that provider. Raw microphone audio is still never written to disk by Meridian.',
      },
    });
    render(<VoicePage />);
    expect(await screen.findByText(/Remote processing disclosed:/)).toBeInTheDocument();
    expect(screen.getAllByText(/leaves this machine/).length).toBeGreaterThan(0);
    expect(screen.getAllByText('Remote processing').length).toBeGreaterThan(0);
  });

  it('reports a disabled backend honestly and blocks connect', async () => {
    installFetch({ status: { ...voiceStatus, enabled: false, available: false } });
    render(<VoicePage />);
    expect(await screen.findByText(/Voice is disabled in backend settings/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Connect voice session' })).toBeDisabled();
  });

  it('connects, streams push-to-talk audio, shows partial and final transcripts and runs commands', async () => {
    installFetch();
    render(<VoicePage />);
    const connectButton = await screen.findByRole('button', { name: 'Connect voice session' });
    await waitFor(() => expect(connectButton).not.toBeDisabled());
    await userEvent.click(connectButton);
    expect(FakeWebSocket.instances).toHaveLength(1);
    const ws = FakeWebSocket.instances[0];
    expect(ws.url).toMatch(/\/api\/voice\/ws$/);
    ws.open();
    expect(ws.messages()).toEqual([
      { type: 'session.start', mode: 'ptt', language: 'en', task_id: null },
    ]);

    act(() => {
      ws.receive({
        type: 'session.ready',
        session_id: 'session-1',
        mode: 'ptt',
        language: 'en',
        task_id: null,
        remote_processing: false,
        disclosure: 'Voice is processed locally on this machine.',
        raw_audio_stored: false,
        stt_route: ['tinyasr', 'faster_whisper'],
        limits: { max_utterance_seconds: 30, interim_interval_ms: 1200 },
      });
      ws.receive({ type: 'status', status: 'idle', muted: false, listening: false });
    });
    expect(await screen.findByRole('button', { name: 'Disconnect' })).toBeInTheDocument();
    expect(screen.getByTestId('voice-status-line').textContent).toContain('Connected · idle');

    const hold = screen.getByRole('button', { name: 'Hold to talk' });
    fireEvent.pointerDown(hold, { button: 0, pointerId: 1 });
    await waitFor(() => {
      expect(ws.messages().some((message) => message.type === 'audio.start')).toBe(true);
    });
    expect(getUserMediaMock).toHaveBeenCalledWith(
      expect.objectContaining({ audio: expect.objectContaining({ channelCount: 1 }) }),
    );
    expect(FakeAudioWorkletNode.instances).toHaveLength(1);
    expect(FakeAudioWorkletNode.instances[0].name).toBe('meridian-voice-capture');

    act(() => {
      FakeAudioWorkletNode.instances[0].emit(new Float32Array(1024).fill(0.25));
    });
    await waitFor(() => {
      expect(ws.messages().some((message) => message.type === 'audio.chunk')).toBe(true);
    });
    const chunk = ws.messages().find((message) => message.type === 'audio.chunk');
    expect(typeof chunk?.pcm).toBe('string');
    expect((chunk?.pcm as string).length).toBeGreaterThan(0);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Hold to talk' })).toHaveTextContent(
        'Release to send',
      );
    });

    fireEvent.pointerUp(hold);
    await waitFor(() => {
      expect(ws.messages().some((message) => message.type === 'audio.stop')).toBe(true);
    });
    expect(trackStopMock).toHaveBeenCalled();

    act(() => {
      ws.receive({
        type: 'transcript.partial',
        text: 'create task about batteries',
        provider: 'tinyasr',
        processing_location: 'local',
      });
    });
    expect(await screen.findByTestId('voice-partial')).toHaveTextContent('create task about batteries');

    act(() => {
      ws.receive({
        type: 'transcript.final',
        text: 'create task about batteries',
        language: 'en',
        provider: 'tinyasr',
        latency_ms: 42,
        processing_location: 'local',
        fallback_used: false,
        unclear: false,
        unclear_reason: null,
        message: null,
      });
      ws.receive({
        type: 'command.result',
        ok: true,
        intent: 'create_task',
        speech: 'Created task task-1.',
        task_id: task1Id,
        approval_id: null,
        error_code: null,
        context_task_id: task1Id,
        processing_location: 'local',
      });
    });
    expect(await screen.findByTestId('voice-final-text')).toHaveTextContent('create task about batteries');
    expect(screen.queryByTestId('voice-partial')).not.toBeInTheDocument();
    expect(await screen.findByText('Created task task-1.')).toBeInTheDocument();
    expect(screen.getByText('Command · create task')).toBeInTheDocument();
    await waitFor(() => {
      expect(window.localStorage.getItem('meridian.selectedTaskId')).toBe(task1Id);
    });

    await userEvent.click(screen.getByRole('button', { name: 'Disconnect' }));
    expect(ws.messages().some((message) => message.type === 'session.end')).toBe(true);
    expect(await screen.findByRole('button', { name: 'Connect voice session' })).toBeInTheDocument();
  });

  it('supports live streaming mode with language choice, interim transcripts and stop', async () => {
    installFetch();
    render(<VoicePage />);
    const connectButton = await screen.findByRole('button', { name: 'Connect voice session' });
    await waitFor(() => expect(connectButton).not.toBeDisabled());
    await userEvent.selectOptions(screen.getByLabelText('Interaction mode'), 'live');
    await userEvent.selectOptions(screen.getByLabelText('Language style'), 'te');
    await userEvent.click(connectButton);
    const ws = FakeWebSocket.instances[0];
    ws.open();
    expect(ws.messages()).toEqual([
      { type: 'session.start', mode: 'live', language: 'te', task_id: null },
    ]);
    act(() => {
      ws.receive({
        type: 'session.ready',
        mode: 'live',
        language: 'te',
        task_id: null,
        remote_processing: false,
        disclosure: 'Voice is processed locally on this machine.',
        raw_audio_stored: false,
        stt_route: ['tinyasr', 'faster_whisper'],
      });
      ws.receive({ type: 'status', status: 'idle', muted: false, listening: false });
    });
    expect(await screen.findByRole('button', { name: 'Start live listening' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Start live listening' }));
    await waitFor(() => {
      expect(ws.messages().some((message) => message.type === 'audio.start')).toBe(true);
    });
    expect(await screen.findByRole('button', { name: 'Stop live listening' })).toBeInTheDocument();
    act(() => {
      FakeAudioWorkletNode.instances[0].emit(new Float32Array(1024).fill(0.1));
    });
    await waitFor(() => {
      expect(ws.messages().some((message) => message.type === 'audio.chunk')).toBe(true);
    });
    act(() => {
      ws.receive({ type: 'status', status: 'listening', muted: false, listening: true });
      ws.receive({ type: 'transcript.partial', text: 'నమస్తే', provider: 'tinyasr' });
    });
    expect(await screen.findByTestId('voice-partial')).toHaveTextContent('నమస్తే');
    expect(screen.getByTestId('voice-status-line').textContent).toContain('Listening');
    expect(screen.getByTestId('voice-status-line').textContent).toContain('Telugu');

    act(() => {
      ws.receive({
        type: 'speech.discarded',
        reason: 'too_short',
        message: 'That was too short to transcribe, so nothing was changed.',
      });
    });
    expect(screen.getAllByText(/That was too short/).length).toBeGreaterThan(0);

    await userEvent.click(screen.getByRole('button', { name: 'Stop live listening' }));
    await waitFor(() => {
      expect(ws.messages().some((message) => message.type === 'audio.stop')).toBe(true);
    });
    expect(await screen.findByRole('button', { name: 'Start live listening' })).toBeInTheDocument();
  });

  it('handles mute, stop, cancel and interrupt controls over the session', async () => {
    installFetch();
    const ws = await connectVoice();
    const messages = () => ws.messages();

    await userEvent.click(screen.getByRole('button', { name: 'Mute microphone' }));
    expect(messages().at(-1)).toEqual({ type: 'mute', muted: true });
    expect(screen.getByRole('button', { name: 'Unmute microphone' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    act(() => {
      ws.receive({ type: 'status', status: 'muted', muted: true, listening: false });
    });
    expect(screen.getByTestId('voice-status-line').textContent).toContain('Muted');
    await userEvent.click(screen.getByRole('button', { name: 'Unmute microphone' }));
    expect(messages().at(-1)).toEqual({ type: 'mute', muted: false });

    await userEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(messages().at(-1)).toEqual({ type: 'stop' });

    act(() => {
      ws.receive({ type: 'transcript.partial', text: 'partial utterance' });
    });
    expect(await screen.findByTestId('voice-partial')).toHaveTextContent('partial utterance');
    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(messages().at(-1)).toEqual({ type: 'cancel' });
    await waitFor(() => expect(screen.queryByTestId('voice-partial')).not.toBeInTheDocument());

    act(() => {
      ws.receive({ type: 'status', status: 'listening', listening: true, muted: false });
    });
    await userEvent.click(screen.getByRole('button', { name: 'Interrupt' }));
    expect(messages().at(-1)).toEqual({ type: 'interrupt' });
    act(() => {
      ws.receive({ type: 'interrupted' });
      ws.receive({ type: 'status', status: 'interrupted', listening: false, muted: false });
    });
    expect(await screen.findByText(/In-flight transcription and audio playback were interrupted/)).toBeInTheDocument();
    expect(screen.getByTestId('voice-status-line').textContent).toContain('Interrupted');

    act(() => {
      ws.receive({
        type: 'error',
        code: 'stt_failed',
        message: 'Speech-to-text failed unexpectedly.',
      });
      ws.receive({ type: 'vad.fallback', message: 'Speech detection (Silero VAD) is unavailable.' });
    });
    expect(screen.getAllByText('Speech-to-text failed unexpectedly.').length).toBeGreaterThan(0);
    expect(screen.getAllByText(/Speech detection \(Silero VAD\) is unavailable/).length).toBeGreaterThan(0);
  });

  it('shows unclear speech safely without claiming task changes', async () => {
    installFetch();
    const ws = await connectVoice();
    const message = "I couldn't hear that clearly, so I didn't change anything. Please try again.";
    act(() => {
      ws.receive({
        type: 'transcript.final',
        text: 'do something unclear',
        language: 'en',
        provider: 'tinyasr',
        latency_ms: 20,
        processing_location: 'local',
        fallback_used: true,
        unclear: true,
        unclear_reason: 'low_confidence',
        message,
      });
      ws.receive({
        type: 'command.result',
        ok: false,
        intent: 'unclear',
        speech: message,
        task_id: null,
        error_code: 'low_confidence',
        processing_location: 'local',
      });
    });
    expect(await screen.findByTestId('voice-final-text')).toHaveTextContent(message);
    expect(screen.getByText(/Unclear speech \(low confidence\)/)).toBeInTheDocument();
    expect(screen.getByText(/not applied/)).toBeInTheDocument();
    expect(window.localStorage.getItem('meridian.selectedTaskId')).toBeNull();
  });

  it('synthesizes speech through the REST endpoint and plays/stops audio in memory', async () => {
    const fetchMock = installFetch();
    render(<VoicePage />);
    await screen.findByText('Telegram TinyASR');
    const input = screen.getByLabelText('Speak text (text-to-speech)');
    await userEvent.type(input, 'Hello there');
    await userEvent.click(screen.getByRole('button', { name: 'Speak' }));
    await waitFor(() => {
      const call = fetchMock.mock.calls.find(
        (entry) => String(entry[0]) === '/api/voice/synthesize',
      );
      expect(call).toBeTruthy();
      const init = call?.[1] as RequestInit;
      expect(init.method).toBe('POST');
      expect(JSON.parse(String(init.body))).toEqual({ text: 'Hello there', language: 'en' });
    });
    expect(await screen.findByText(/Playing synthesized speech/)).toBeInTheDocument();
    expect(screen.getByText('Synthesized speech')).toBeInTheDocument();
    expect(FakeAudioContext.sources).toHaveLength(1);
    expect(FakeAudioContext.sources[0].start).toHaveBeenCalled();
    await userEvent.click(screen.getByRole('button', { name: 'Stop playback' }));
    await waitFor(() => {
      expect(screen.queryByText(/Playing synthesized speech/)).not.toBeInTheDocument();
    });
    expect(FakeAudioContext.sources[0].stop).toHaveBeenCalled();
  });

  it('interrupt aborts in-flight synthesis and never plays stale audio', async () => {
    const fetchMock = installFetch({ deferredSynth: true });
    render(<VoicePage />);
    await screen.findByText('Telegram TinyASR');
    await userEvent.type(screen.getByLabelText('Speak text (text-to-speech)'), 'Hello there');
    await userEvent.click(screen.getByRole('button', { name: 'Speak' }));
    expect(await screen.findByRole('button', { name: 'Synthesizing…' })).toBeInTheDocument();
    const call = fetchMock.mock.calls.find((entry) => String(entry[0]) === '/api/voice/synthesize');
    const init = call?.[1] as RequestInit;
    expect(init.signal).toBeInstanceOf(AbortSignal);
    expect(init.signal?.aborted).toBe(false);

    await userEvent.click(screen.getByRole('button', { name: 'Interrupt' }));
    expect(init.signal?.aborted).toBe(true);
    expect(screen.getByRole('button', { name: 'Speak' })).not.toBeDisabled();

    // Even if a resolver fires after the abort, no audio/timeline entry may appear.
    deferredSynthResolvers.forEach((resolve) => resolve());
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(FakeAudioContext.sources).toHaveLength(0);
    expect(screen.queryByText(/Playing synthesized speech/)).not.toBeInTheDocument();
    expect(screen.queryByText('Synthesized speech')).not.toBeInTheDocument();
  });

  it('surfaces microphone permission errors without sending audio.start', async () => {
    installFetch();
    getUserMediaMock.mockRejectedValueOnce(
      Object.assign(new Error('denied'), { name: 'NotAllowedError' }),
    );
    const ws = await connectVoice();
    fireEvent.pointerDown(screen.getByRole('button', { name: 'Hold to talk' }), {
      button: 0,
      pointerId: 1,
    });
    await waitFor(() => {
      expect(screen.getAllByText(/Microphone permission was denied/).length).toBeGreaterThan(0);
    });
    expect(ws.messages().some((message) => message.type === 'audio.start')).toBe(false);
    expect(screen.getByRole('button', { name: 'Hold to talk' })).toBeInTheDocument();
  });

  it('shows server errors and TTS failures honestly', async () => {
    installFetch({ synthError: true });
    render(<VoicePage />);
    await screen.findByText('Telegram TinyASR');
    await userEvent.type(screen.getByLabelText('Speak text (text-to-speech)'), 'Hello');
    await userEvent.click(screen.getByRole('button', { name: 'Speak' }));
    expect(await screen.findByText('TTS provider failed.')).toBeInTheDocument();
  });
});

const task1Id = 'task-1';
