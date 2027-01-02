import { useCallback, useEffect, useRef, useState } from 'react';
import {
  api,
  voiceWebSocketUrl,
  type Task,
  type VoiceLanguage,
  type VoiceMode,
  type VoiceProviderInfo,
  type VoiceStatusResponse,
} from '../api/client';
import { StatusPill, type Tone } from '../components/StatusPill';
import { TaskPicker } from '../components/TaskBits';
import { useSelectedTaskId } from '../state/selectedTask';
import { Pcm16Player, VoiceAudioCapture } from '../voice/audio';

type ConnectionState = 'disconnected' | 'connecting' | 'connected';

interface TimelineEntry {
  id: number;
  kind: 'partial' | 'final' | 'command' | 'system' | 'warning' | 'error' | 'tts';
  title: string;
  text: string;
  meta?: string;
  ok?: boolean;
}

interface TranscriptRecord {
  text: string;
  message?: string;
  unclear: boolean;
  provider?: string;
  language?: string;
  latencyMs?: number;
  processingLocation?: string;
  fallbackUsed?: boolean;
}

const LANGUAGES: Array<{ value: VoiceLanguage; label: string }> = [
  { value: 'en', label: 'English' },
  { value: 'te', label: 'Telugu' },
  { value: 'tenglish', label: 'Tenglish (Telugu + English)' },
];

const MODES: Array<{ value: VoiceMode; label: string }> = [
  { value: 'ptt', label: 'Push-to-Talk' },
  { value: 'live', label: 'Live Streaming' },
];

function languageLabel(value: unknown): string {
  return LANGUAGES.find((entry) => entry.value === value)?.label ?? String(value ?? 'English');
}

function modeLabel(value: unknown): string {
  return MODES.find((entry) => entry.value === value)?.label ?? String(value ?? 'Push-to-Talk');
}

function sessionStatusLabel(status: string): string {
  switch (status) {
    case 'disconnected':
      return 'Disconnected';
    case 'connecting':
      return 'Connecting…';
    case 'idle':
      return 'Connected · idle';
    case 'listening':
      return 'Listening';
    case 'speech':
      return 'Hearing speech';
    case 'processing':
      return 'Transcribing…';
    case 'muted':
      return 'Muted';
    case 'stopped':
      return 'Stopped';
    case 'cancelled':
      return 'Cancelled';
    case 'interrupted':
      return 'Interrupted';
    default:
      return status;
  }
}

function sessionStatusTone(status: string): Tone {
  switch (status) {
    case 'listening':
    case 'speech':
    case 'processing':
      return 'ok';
    case 'muted':
    case 'stopped':
    case 'cancelled':
    case 'interrupted':
      return 'warn';
    case 'idle':
      return 'info';
    default:
      return 'neutral';
  }
}

function providerSummary(provider: VoiceProviderInfo): string {
  const parts = [
    `Languages: ${provider.languages.join(', ')}`,
    `Processing: ${provider.processing_location}`,
    `Licence: ${provider.licence}`,
  ];
  if (provider.route && provider.route.length > 0) {
    parts.push(`Route: ${provider.route.join(', ')}`);
  }
  return parts.join(' · ');
}

interface VoicePageProps {
  onNavigate?: (section: string) => void;
}

export function VoicePage({ onNavigate }: VoicePageProps) {
  const [status, setStatus] = useState<VoiceStatusResponse | null>(null);
  const [statusError, setStatusError] = useState<string | null>(null);
  const [loadingStatus, setLoadingStatus] = useState(true);
  const [tasks, setTasks] = useState<Task[]>([]);
  const [selectedTaskId, setSelectedTaskId] = useSelectedTaskId();

  const [language, setLanguage] = useState<VoiceLanguage>('en');
  const [mode, setMode] = useState<VoiceMode>('ptt');
  const [connection, setConnection] = useState<ConnectionState>('disconnected');
  const [sessionStatus, setSessionStatus] = useState('disconnected');
  const [sessionReady, setSessionReady] = useState<Record<string, unknown> | null>(null);
  const [muted, setMuted] = useState(false);
  const [capturing, setCapturing] = useState(false);
  const [captureStarting, setCaptureStarting] = useState(false);

  const [partial, setPartial] = useState('');
  const [lastFinal, setLastFinal] = useState<TranscriptRecord | null>(null);
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [warning, setWarning] = useState<string | null>(null);

  const [speakText, setSpeakText] = useState('');
  const [synthesizing, setSynthesizing] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [playingText, setPlayingText] = useState<string | null>(null);

  const wsRef = useRef<WebSocket | null>(null);
  const captureRef = useRef<VoiceAudioCapture | null>(null);
  const playerRef = useRef<Pcm16Player | null>(null);
  const streamEnabledRef = useRef(false);
  const holdingRef = useRef(false);
  const capturingRef = useRef(false);
  const captureStartingRef = useRef(false);
  const mutedRef = useRef(false);
  const playTokenRef = useRef(0);
  const synthTokenRef = useRef(0);
  const synthControllerRef = useRef<AbortController | null>(null);
  const entryIdRef = useRef(0);
  const languageRef = useRef(language);
  const modeRef = useRef(mode);

  languageRef.current = language;
  modeRef.current = mode;
  mutedRef.current = muted;

  const pushTimeline = useCallback((entry: Omit<TimelineEntry, 'id'>) => {
    entryIdRef.current += 1;
    const withId: TimelineEntry = { ...entry, id: entryIdRef.current };
    setTimeline((current) => [...current.slice(-49), withId]);
  }, []);

  const loadStatus = useCallback(async (quiet = false) => {
    if (!quiet) setLoadingStatus(true);
    try {
      const data = await api.getVoiceStatus();
      setStatus(data);
      setStatusError(null);
    } catch (err) {
      if (!quiet) {
        setStatus(null);
        setStatusError(err instanceof Error ? err.message : 'Unable to load voice status');
      }
    } finally {
      if (!quiet) setLoadingStatus(false);
    }
  }, []);

  const refreshTasks = useCallback(async () => {
    try {
      const data = await api.listTasks();
      setTasks(data.tasks);
    } catch {
      // Task picker is a convenience; command results report real errors.
    }
  }, []);

  useEffect(() => {
    void loadStatus();
    void refreshTasks();
  }, [loadStatus, refreshTasks]);

  const stopCaptureInternal = useCallback(async () => {
    streamEnabledRef.current = false;
    capturingRef.current = false;
    const capture = captureRef.current;
    if (capture) {
      await capture.stop();
    }
    setCapturing(false);
  }, []);

  const stopPlayer = useCallback(() => {
    playTokenRef.current += 1;
    playerRef.current?.stop();
    setPlaying(false);
    setPlayingText(null);
  }, []);

  const cancelSynthesis = useCallback(() => {
    synthTokenRef.current += 1;
    const controller = synthControllerRef.current;
    synthControllerRef.current = null;
    if (controller) controller.abort();
    setSynthesizing(false);
  }, []);

  const playAudio = useCallback(
    async (pcmBase64: string, sampleRate: number, text: string): Promise<boolean> => {
      if (!pcmBase64) return false;
      const token = ++playTokenRef.current;
      if (!playerRef.current) playerRef.current = new Pcm16Player();
      const player = playerRef.current;
      setPlaying(true);
      setPlayingText(text);
      try {
        await player.play(pcmBase64, sampleRate);
        return true;
      } catch (err) {
        if (playTokenRef.current === token) {
          setError(err instanceof Error ? err.message : 'Could not play synthesized audio.');
        }
        return false;
      } finally {
        if (playTokenRef.current === token) {
          setPlaying(false);
          setPlayingText(null);
        }
      }
    },
    [],
  );

  const sendMessage = useCallback((payload: Record<string, unknown>): boolean => {
    const ws = wsRef.current;
    if (!ws || ws.readyState !== 1) return false;
    try {
      ws.send(JSON.stringify(payload));
      return true;
    } catch {
      setError('Could not send the voice message because the session is closing.');
      return false;
    }
  }, []);

  const handleServerEvent = useCallback(
    (data: Record<string, unknown>) => {
      const type = typeof data.type === 'string' ? data.type : '';
      switch (type) {
        case 'session.ready': {
          setConnection('connected');
          setSessionReady(data);
          setSessionStatus('idle');
          setMuted(false);
          mutedRef.current = false;
          const readyTaskId = typeof data.task_id === 'string' ? data.task_id : '';
          if (readyTaskId) setSelectedTaskId(readyTaskId);
          pushTimeline({
            kind: 'system',
            title: 'Voice session ready',
            text: `${modeLabel(data.mode)} · ${languageLabel(data.language)}`,
            meta:
              typeof data.disclosure === 'string' && data.remote_processing
                ? data.disclosure
                : undefined,
          });
          if (data.remote_processing === true && typeof data.disclosure === 'string') {
            setWarning(data.disclosure);
          }
          break;
        }
        case 'status': {
          if (typeof data.status === 'string') {
            setSessionStatus(data.status);
            if (data.status === 'listening' && typeof data.listening === 'boolean' && !data.listening) {
              setCapturing(false);
            }
          }
          if (typeof data.muted === 'boolean') {
            setMuted(data.muted);
            mutedRef.current = data.muted;
          }
          break;
        }
        case 'transcript.partial': {
          setPartial(typeof data.text === 'string' ? data.text : '');
          break;
        }
        case 'transcript.final': {
          setPartial('');
          const unclear = data.unclear === true;
          const text = typeof data.text === 'string' ? data.text : '';
          const message = typeof data.message === 'string' ? data.message : undefined;
          const record: TranscriptRecord = {
            text,
            message,
            unclear,
            provider: typeof data.provider === 'string' ? data.provider : undefined,
            language: typeof data.language === 'string' ? data.language : undefined,
            latencyMs: typeof data.latency_ms === 'number' ? data.latency_ms : undefined,
            processingLocation:
              typeof data.processing_location === 'string' ? data.processing_location : undefined,
            fallbackUsed: data.fallback_used === true,
          };
          setLastFinal(record);
          const metaParts = [
            record.provider ? `Provider: ${record.provider}` : null,
            record.language ? `Language: ${record.language}` : null,
            typeof record.latencyMs === 'number' ? `${record.latencyMs} ms` : null,
            record.processingLocation ? `Processing: ${record.processingLocation}` : null,
            record.fallbackUsed ? 'fallback provider used' : null,
          ].filter(Boolean);
          pushTimeline({
            kind: unclear ? 'warning' : 'final',
            title: unclear
              ? `Unclear speech${typeof data.unclear_reason === 'string' ? ` (${data.unclear_reason.replace(/_/g, ' ')})` : ''}`
              : 'Transcript',
            text: unclear ? message || text || 'Speech was unclear; nothing was changed.' : text,
            meta: metaParts.join(' · ') || undefined,
          });
          break;
        }
        case 'command.result': {
          const ok = data.ok === true;
          const speech = typeof data.speech === 'string' ? data.speech : '';
          const intent = typeof data.intent === 'string' ? data.intent : 'unknown';
          const metaParts = [
            typeof data.task_id === 'string' ? `Task: ${data.task_id}` : null,
            typeof data.approval_id === 'string' ? `Approval: ${data.approval_id}` : null,
            typeof data.error_code === 'string' ? `Error: ${data.error_code}` : null,
            typeof data.processing_location === 'string'
              ? `Processing: ${data.processing_location}`
              : null,
          ].filter(Boolean);
          pushTimeline({
            kind: 'command',
            title: `Command · ${intent.replace(/_/g, ' ')}`,
            text: speech || (ok ? 'Command completed.' : 'Command failed without changing anything.'),
            meta: metaParts.join(' · ') || undefined,
            ok,
          });
          if (typeof data.context_task_id === 'string' && data.context_task_id) {
            setSelectedTaskId(data.context_task_id);
          }
          void refreshTasks();
          break;
        }
        case 'tts.audio': {
          const pcm = typeof data.pcm_base64 === 'string' ? data.pcm_base64 : '';
          const rate = typeof data.sample_rate === 'number' ? data.sample_rate : 16000;
          const text = typeof data.text === 'string' ? data.text : '';
          void playAudio(pcm, rate, text);
          break;
        }
        case 'tts.error': {
          setError(typeof data.message === 'string' ? data.message : 'Text-to-speech failed.');
          break;
        }
        case 'vad.fallback': {
          const message =
            typeof data.message === 'string'
              ? data.message
              : 'Speech detection is unavailable; processing audio as a single utterance.';
          setWarning(message);
          pushTimeline({ kind: 'warning', title: 'VAD fallback', text: message });
          break;
        }
        case 'utterance.max_length': {
          const message =
            typeof data.message === 'string'
              ? data.message
              : 'Maximum utterance length reached; processing the captured audio.';
          setWarning(message);
          pushTimeline({ kind: 'warning', title: 'Utterance limit', text: message });
          break;
        }
        case 'speech.discarded': {
          const message =
            typeof data.message === 'string'
              ? data.message
              : 'That was too short to transcribe, so nothing was changed.';
          setNotice(message);
          pushTimeline({ kind: 'warning', title: 'Speech discarded', text: message });
          break;
        }
        case 'interrupted': {
          cancelSynthesis();
          stopPlayer();
          setPartial('');
          pushTimeline({
            kind: 'system',
            title: 'Interrupted',
            text: 'In-flight transcription and audio playback were interrupted.',
          });
          break;
        }
        case 'cancelled': {
          setPartial('');
          pushTimeline({
            kind: 'system',
            title: 'Cancelled',
            text: 'The current utterance was discarded and nothing was changed.',
          });
          break;
        }
        case 'error': {
          const message = typeof data.message === 'string' ? data.message : 'Voice session error.';
          setError(message);
          pushTimeline({
            kind: 'error',
            title: typeof data.code === 'string' ? `Error (${data.code})` : 'Error',
            text: message,
          });
          break;
        }
        default:
          break;
      }
    },
    [cancelSynthesis, playAudio, pushTimeline, refreshTasks, setSelectedTaskId, stopPlayer],
  );

  const closeSessionState = useCallback(() => {
    streamEnabledRef.current = false;
    holdingRef.current = false;
    capturingRef.current = false;
    captureStartingRef.current = false;
    setCapturing(false);
    setCaptureStarting(false);
    setConnection('disconnected');
    setSessionStatus('disconnected');
    setSessionReady(null);
    setMuted(false);
    mutedRef.current = false;
    cancelSynthesis();
    stopPlayer();
  }, [cancelSynthesis, stopPlayer]);

  useEffect(() => {
    return () => {
      streamEnabledRef.current = false;
      const ws = wsRef.current;
      wsRef.current = null;
      if (ws) {
        try {
          ws.close();
        } catch {
          // already closed
        }
      }
      const capture = captureRef.current;
      if (capture) void capture.stop();
      playerRef.current?.stop();
      playTokenRef.current += 1;
      synthTokenRef.current += 1;
      const controller = synthControllerRef.current;
      synthControllerRef.current = null;
      if (controller) controller.abort();
    };
  }, []);

  const connect = useCallback(() => {
    if (connection !== 'disconnected') return;
    if (!status?.enabled) {
      setError('Voice is disabled in settings.');
      return;
    }
    setError(null);
    setWarning(null);
    setNotice(null);
    setConnection('connecting');
    setSessionStatus('connecting');
    let ws: WebSocket;
    try {
      ws = new WebSocket(voiceWebSocketUrl());
    } catch {
      setConnection('disconnected');
      setSessionStatus('disconnected');
      setError('Could not create the voice WebSocket connection.');
      return;
    }
    wsRef.current = ws;
    ws.onopen = () => {
      if (wsRef.current !== ws) return;
      try {
        ws.send(
          JSON.stringify({
            type: 'session.start',
            mode: modeRef.current,
            language: languageRef.current,
            task_id: selectedTaskId || null,
          }),
        );
      } catch {
        setError('Could not start the voice session.');
      }
    };
    ws.onmessage = (event: MessageEvent) => {
      if (wsRef.current !== ws) return;
      let parsed: unknown;
      try {
        parsed = JSON.parse(String(event.data));
      } catch {
        setError('Received an invalid message from the voice session.');
        return;
      }
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        handleServerEvent(parsed as Record<string, unknown>);
      }
    };
    ws.onerror = () => {
      if (wsRef.current !== ws) return;
      setError('Lost the voice session connection. Check that the backend is running.');
    };
    ws.onclose = () => {
      if (wsRef.current !== ws) return;
      wsRef.current = null;
      const capture = captureRef.current;
      if (capture) void capture.stop();
      closeSessionState();
      pushTimeline({ kind: 'system', title: 'Voice session closed', text: 'Disconnected from the backend.' });
    };
  }, [closeSessionState, connection, handleServerEvent, pushTimeline, selectedTaskId, status]);

  const disconnect = useCallback(() => {
    const ws = wsRef.current;
    wsRef.current = null;
    const capture = captureRef.current;
    if (capture) void capture.stop();
    if (ws) {
      try {
        if (ws.readyState === 1) {
          ws.send(JSON.stringify({ type: 'session.end' }));
        }
        ws.close();
      } catch {
        // closing anyway
      }
    }
    closeSessionState();
    setPartial('');
    pushTimeline({ kind: 'system', title: 'Voice session ended', text: 'Microphone capture stopped.' });
  }, [closeSessionState, pushTimeline]);

  const ensureCapture = useCallback(async (): Promise<boolean> => {
    if (capturingRef.current) return true;
    if (captureStartingRef.current) return false;
    captureStartingRef.current = true;
    setCaptureStarting(true);
    setError(null);
    try {
      if (!captureRef.current) {
        captureRef.current = new VoiceAudioCapture();
      }
      await captureRef.current.start({
        onChunk: (pcm) => {
          if (!streamEnabledRef.current || mutedRef.current) return;
          const ws = wsRef.current;
          if (!ws || ws.readyState !== 1) return;
          try {
            ws.send(JSON.stringify({ type: 'audio.chunk', pcm }));
          } catch {
            setError('Could not send microphone audio to the voice session.');
          }
        },
        onError: (message) => setError(message),
      });
      return true;
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not start microphone capture.');
      pushTimeline({
        kind: 'error',
        title: 'Microphone unavailable',
        text: err instanceof Error ? err.message : 'Could not start microphone capture.',
      });
      return false;
    } finally {
      captureStartingRef.current = false;
      setCaptureStarting(false);
    }
  }, [pushTimeline]);

  const beginCaptureAndListen = useCallback(async (): Promise<boolean> => {
    if (connection !== 'connected' || !wsRef.current) {
      setError('Connect to a voice session before capturing audio.');
      return false;
    }
    const ok = await ensureCapture();
    if (!ok) return false;
    const sent = sendMessage({ type: 'audio.start' });
    if (!sent) {
      await stopCaptureInternal();
      return false;
    }
    streamEnabledRef.current = true;
    capturingRef.current = true;
    setCapturing(true);
    return true;
  }, [connection, ensureCapture, sendMessage, stopCaptureInternal]);

  const startPtt = useCallback(async () => {
    if (modeRef.current !== 'ptt' || holdingRef.current || capturingRef.current) return;
    if (connection !== 'connected' || mutedRef.current) return;
    holdingRef.current = true;
    setError(null);
    setPartial('');
    const started = await beginCaptureAndListen();
    if (!holdingRef.current) {
      if (started) {
        sendMessage({ type: 'audio.stop' });
        await stopCaptureInternal();
      }
      holdingRef.current = false;
      return;
    }
    if (!started) {
      holdingRef.current = false;
    }
  }, [beginCaptureAndListen, connection, sendMessage, stopCaptureInternal]);

  const stopPtt = useCallback(() => {
    if (!holdingRef.current) return;
    holdingRef.current = false;
    if (!capturingRef.current) return;
    streamEnabledRef.current = false;
    capturingRef.current = false;
    void stopCaptureInternal();
    sendMessage({ type: 'audio.stop' });
  }, [sendMessage, stopCaptureInternal]);

  const startLive = useCallback(async () => {
    if (modeRef.current !== 'live' || capturingRef.current) return;
    if (connection !== 'connected' || mutedRef.current) return;
    setError(null);
    setPartial('');
    await beginCaptureAndListen();
  }, [beginCaptureAndListen, connection]);

  const stopLive = useCallback(() => {
    if (!capturingRef.current) return;
    streamEnabledRef.current = false;
    capturingRef.current = false;
    void stopCaptureInternal();
    sendMessage({ type: 'audio.stop' });
  }, [sendMessage, stopCaptureInternal]);

  const toggleMute = useCallback(() => {
    if (connection !== 'connected') return;
    const next = !mutedRef.current;
    mutedRef.current = next;
    setMuted(next);
    sendMessage({ type: 'mute', muted: next });
    setNotice(next ? 'Microphone is muted; audio chunks are not sent.' : null);
  }, [connection, sendMessage]);

  const stopListening = useCallback(() => {
    if (connection !== 'connected') return;
    holdingRef.current = false;
    void stopCaptureInternal();
    setPartial('');
    sendMessage({ type: 'stop' });
  }, [connection, sendMessage, stopCaptureInternal]);

  const cancelUtterance = useCallback(() => {
    if (connection !== 'connected') return;
    holdingRef.current = false;
    void stopCaptureInternal();
    setPartial('');
    sendMessage({ type: 'cancel' });
  }, [connection, sendMessage, stopCaptureInternal]);

  const interrupt = useCallback(() => {
    holdingRef.current = false;
    if (capturingRef.current || captureStartingRef.current) {
      void stopCaptureInternal();
    }
    cancelSynthesis();
    stopPlayer();
    setPartial('');
    if (connection === 'connected') {
      sendMessage({ type: 'interrupt' });
    }
  }, [cancelSynthesis, connection, sendMessage, stopCaptureInternal, stopPlayer]);

  const speak = async (event: React.FormEvent) => {
    event.preventDefault();
    const cleaned = speakText.trim();
    if (!cleaned || synthesizing) return;
    const limit = status?.limits.max_tts_chars ?? 2000;
    if (cleaned.length > limit) {
      setError(`Text exceeds the ${limit} character limit for synthesized speech.`);
      return;
    }
    const token = ++synthTokenRef.current;
    const controller = new AbortController();
    synthControllerRef.current = controller;
    setSynthesizing(true);
    setError(null);
    try {
      const result = await api.synthesizeSpeech(cleaned, language, controller.signal);
      // Interrupt/cancel/disconnect can abort synthesis while the request is in flight;
      // never start playback for an aborted request.
      if (token !== synthTokenRef.current || controller.signal.aborted) return;
      synthControllerRef.current = null;
      setSynthesizing(false);
      pushTimeline({
        kind: 'tts',
        title: 'Synthesized speech',
        text: cleaned,
        meta: `Provider: ${result.provider} · ${result.duration_ms} ms audio · ${result.latency_ms} ms synthesis · Processing: ${result.processing_location}`,
      });
      const played = await playAudio(result.pcm_base64, result.sample_rate, cleaned);
      if (!played && result.pcm_base64 && token === synthTokenRef.current) {
        setError('Synthesized audio could not be played in this browser.');
      }
    } catch (err) {
      if (token !== synthTokenRef.current || controller.signal.aborted) return;
      synthControllerRef.current = null;
      setSynthesizing(false);
      setError(err instanceof Error ? err.message : 'Text-to-speech failed.');
    }
  };

  const audioPlaying = playing;
  const statusTone = sessionStatusTone(sessionStatus);
  const listeningActive = capturing && !muted;
  const connected = connection === 'connected';
  const voiceDisabled = status !== null && !status.enabled;
  const canConnect = connected || connection === 'connecting' || (!statusError && !!status?.enabled);
  const taskContextId = typeof sessionReady?.task_id === 'string' ? sessionReady.task_id : null;
  const activeDisclosure =
    typeof sessionReady?.disclosure === 'string' ? sessionReady.disclosure : status?.disclosure;
  const remoteActive =
    sessionReady?.remote_processing === true || status?.remote_processing === true;

  return (
    <section className="page" aria-labelledby="voice-title">
      <header className="page-header">
        <div>
          <p className="eyebrow">Assist</p>
          <h1 id="voice-title">Voice Assistant</h1>
          <p className="page-subtitle">
            Speak English, Telugu or Tenglish with push-to-talk or live streaming. Voice commands go
            through the same task API and approval system as typed commands, and raw audio is never
            written to disk.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => {
              void loadStatus();
              void refreshTasks();
            }}
            disabled={loadingStatus}
          >
            {loadingStatus ? 'Refreshing…' : 'Refresh status'}
          </button>
          {onNavigate && (
            <button type="button" className="btn btn-secondary" onClick={() => onNavigate('history')}>
              Task History
            </button>
          )}
        </div>
      </header>

      {statusError && (
        <div className="alert alert-error" role="alert">
          {statusError}
        </div>
      )}
      {voiceDisabled && (
        <div className="alert alert-error" role="alert">
          Voice is disabled in backend settings (`VOICE_ENABLED=false`). No voice controls can run
          until it is enabled.
        </div>
      )}
      {error && (
        <div className="alert alert-error" role="alert">
          {error}
        </div>
      )}
      {warning && (
        <div className="alert alert-warn" role="alert">
          {warning}
        </div>
      )}
      {notice && (
        <div className="alert alert-info" role="status">
          {notice}
        </div>
      )}

      <div className="voice-layout">
        <div className="voice-main">
          <article className="card">
            <div className="card-title-row">
              <div>
                <h2>Voice session</h2>
                <p className="muted small-note voice-tight">
                  Audio is captured in your browser, sent over the same-origin WebSocket, and
                  processed in memory. Nothing is stored as raw audio.
                </p>
              </div>
              <StatusPill tone={statusTone}>{sessionStatusLabel(sessionStatus)}</StatusPill>
            </div>

            {activeDisclosure && (
              <div className={`alert ${remoteActive ? 'alert-warn' : 'alert-info'}`} role="note">
                <strong>{remoteActive ? 'Remote processing disclosed: ' : 'Local processing: '}</strong>
                {activeDisclosure}
              </div>
            )}

            <div className="voice-controls-grid">
              <label className="field-label" htmlFor="voice-language">
                Language style
                <select
                  id="voice-language"
                  className="select-input"
                  value={language}
                  onChange={(event) => setLanguage(event.target.value as VoiceLanguage)}
                  disabled={connection !== 'disconnected'}
                >
                  {LANGUAGES.map((entry) => (
                    <option key={entry.value} value={entry.value}>
                      {entry.label}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field-label" htmlFor="voice-mode">
                Interaction mode
                <select
                  id="voice-mode"
                  className="select-input"
                  value={mode}
                  onChange={(event) => setMode(event.target.value as VoiceMode)}
                  disabled={connection !== 'disconnected'}
                >
                  {MODES.map((entry) => (
                    <option key={entry.value} value={entry.value}>
                      {entry.label}
                    </option>
                  ))}
                </select>
              </label>
              <TaskPicker
                tasks={tasks}
                value={selectedTaskId}
                onChange={setSelectedTaskId}
                id="voice-task-picker"
                disabled={connection !== 'disconnected'}
              />
            </div>
            {taskContextId && (
              <p className="muted small-note">
                Session task context: <span className="mono">{taskContextId}</span>
              </p>
            )}

            <div className="button-row">
              {!connected ? (
                <button
                  type="button"
                  className="btn btn-primary"
                  onClick={connect}
                  disabled={connection === 'connecting' || !canConnect || voiceDisabled}
                >
                  {connection === 'connecting' ? 'Connecting…' : 'Connect voice session'}
                </button>
              ) : (
                <button type="button" className="btn btn-secondary" onClick={disconnect}>
                  Disconnect
                </button>
              )}
              <button
                type="button"
                className="btn btn-secondary"
                onClick={toggleMute}
                disabled={!connected}
                aria-pressed={muted}
              >
                {muted ? 'Unmute microphone' : 'Mute microphone'}
              </button>
            </div>

            {mode === 'ptt' ? (
              <div className="voice-ptt-block">
                <button
                  type="button"
                  className={`voice-hold-button ${capturing && mode === 'ptt' ? 'voice-hold-button-active' : ''}`}
                  aria-label="Hold to talk"
                  aria-pressed={capturing && mode === 'ptt'}
                  onPointerDown={(event) => {
                    if (event.button !== undefined && event.button !== 0) return;
                    event.preventDefault();
                    try {
                      event.currentTarget.setPointerCapture?.(event.pointerId);
                    } catch {
                      // pointer capture is optional
                    }
                    void startPtt();
                  }}
                  onPointerUp={(event) => {
                    event.preventDefault();
                    stopPtt();
                  }}
                  onPointerCancel={stopPtt}
                  onLostPointerCapture={stopPtt}
                  onKeyDown={(event) => {
                    if (event.key === ' ' || event.key === 'Enter') {
                      event.preventDefault();
                      if (!event.repeat) void startPtt();
                    }
                  }}
                  onKeyUp={(event) => {
                    if (event.key === ' ' || event.key === 'Enter') {
                      event.preventDefault();
                      stopPtt();
                    }
                  }}
                  disabled={!connected || muted || voiceDisabled}
                >
                  {captureStarting
                    ? 'Starting microphone…'
                    : capturing
                      ? 'Release to send'
                      : 'Hold to talk'}
                </button>
                <p className="muted small-note voice-tight">
                  Hold the button (or hold Space/Enter) while speaking, then release to transcribe and
                  run the command. Short or unclear speech changes nothing.
                </p>
              </div>
            ) : (
              <div className="voice-ptt-block">
                <button
                  type="button"
                  className={`btn ${capturing ? 'btn-danger' : 'btn-primary'} voice-live-button`}
                  onClick={capturing ? stopLive : () => void startLive()}
                  disabled={!connected || muted || voiceDisabled || captureStarting}
                >
                  {captureStarting
                    ? 'Starting microphone…'
                    : capturing
                      ? 'Stop live listening'
                      : 'Start live listening'}
                </button>
                <p className="muted small-note voice-tight">
                  Live streaming monitors the microphone with Silero VAD, shows interim transcripts and
                  finalizes each utterance automatically.
                </p>
              </div>
            )}

            <div className="button-row voice-action-row">
              <button
                type="button"
                className="btn btn-secondary"
                onClick={stopListening}
                disabled={!connected}
              >
                Stop
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={cancelUtterance}
                disabled={!connected}
              >
                Cancel
              </button>
              <button
                type="button"
                className="btn btn-danger"
                onClick={interrupt}
                disabled={!connected && !audioPlaying && !synthesizing}
              >
                Interrupt
              </button>
            </div>
            <p className="muted small-note voice-tight">
              Stop finishes listening and processes any captured speech. Cancel discards the current
              utterance or in-flight transcription without changing anything. Interrupt halts
              transcription, synthesis and audio playback immediately.
            </p>

            <form className="voice-speak-form" onSubmit={(event) => void speak(event)}>
              <label className="field-label" htmlFor="voice-speak-text">
                Speak text (text-to-speech)
                <input
                  id="voice-speak-text"
                  type="text"
                  className="text-input"
                  value={speakText}
                  onChange={(event) => setSpeakText(event.target.value)}
                  placeholder="Type a response to hear it spoken"
                  maxLength={status?.limits.max_tts_chars ?? 2000}
                  disabled={synthesizing || voiceDisabled}
                />
              </label>
              <button
                type="submit"
                className="btn btn-primary"
                disabled={
                  synthesizing || voiceDisabled || !speakText.trim() || status?.tts === undefined
                }
              >
                {synthesizing ? 'Synthesizing…' : 'Speak'}
              </button>
            </form>
            {playing && (
              <div className="voice-playing" role="status">
                <span>Playing synthesized speech{playingText ? `: ${playingText}` : ''}</span>
                <button type="button" className="btn btn-small btn-secondary" onClick={interrupt}>
                  Stop playback
                </button>
              </div>
            )}
          </article>

          <article className="card voice-transcript-card" aria-live="polite" aria-label="Live transcript">
            <div className="card-title-row">
              <h2>Live transcript</h2>
              <span className="voice-listening-indicator" aria-hidden="true">
                <span
                  className={`dot voice-dot ${listeningActive ? 'voice-dot-active' : ''}`}
                />
                {sessionStatusLabel(sessionStatus)}
              </span>
            </div>
            <p className="muted voice-tight" data-testid="voice-status-line">
              Status: {sessionStatusLabel(sessionStatus)} · Mode: {modeLabel(sessionReady?.mode ?? mode)}{' '}
              · Language: {languageLabel(sessionReady?.language ?? language)}
            </p>
            <div className="voice-transcript-box">
              {partial ? (
                <p className="voice-partial" data-testid="voice-partial">
                  {partial}
                </p>
              ) : lastFinal ? (
                lastFinal.unclear ? (
                  <p className="voice-unclear" data-testid="voice-final-text">
                    {lastFinal.message || 'Speech was unclear; nothing was changed.'}
                  </p>
                ) : (
                  <p className="voice-final" data-testid="voice-final-text">
                    {lastFinal.text}
                  </p>
                )
              ) : (
                <p className="muted" data-testid="voice-final-text">
                  {connected
                    ? 'Ready. Start speaking to see the live transcript here.'
                    : 'Not connected. Choose a language and mode, then connect a voice session.'}
                </p>
              )}
              {lastFinal && (
                <p className="muted small-note voice-tight">
                  {lastFinal.provider ? `Provider: ${lastFinal.provider}` : 'No transcript'}
                  {typeof lastFinal.latencyMs === 'number' ? ` · ${lastFinal.latencyMs} ms` : ''}
                  {lastFinal.processingLocation ? ` · Processing: ${lastFinal.processingLocation}` : ''}
                  {lastFinal.fallbackUsed ? ' · fallback provider used' : ''}
                </p>
              )}
            </div>

            <h3>Voice activity</h3>
            {timeline.length === 0 ? (
              <p className="muted">No voice activity yet.</p>
            ) : (
              <ol className="voice-timeline" aria-label="Voice activity">
                {[...timeline].reverse().map((entry) => (
                  <li key={entry.id} className={`voice-timeline-item voice-timeline-${entry.kind}`}>
                    <div className="voice-timeline-head">
                      <strong>{entry.title}</strong>
                      {entry.ok === true && <StatusPill tone="ok">ok</StatusPill>}
                      {entry.ok === false && <StatusPill tone="bad">not applied</StatusPill>}
                    </div>
                    <div className="voice-timeline-text">{entry.text}</div>
                    {entry.meta && <div className="muted small-note voice-tight">{entry.meta}</div>}
                  </li>
                ))}
              </ol>
            )}
          </article>
        </div>

        <aside className="voice-side">
          <article className="card">
            <h2>Engine and disclosure</h2>
            {loadingStatus && !status ? (
              <p className="muted">Loading voice capabilities…</p>
            ) : status ? (
              <>
                <div className="badge-row">
                  <StatusPill tone={status.enabled ? 'ok' : 'warn'}>
                    {status.enabled ? 'Voice enabled' : 'Voice disabled'}
                  </StatusPill>
                  <StatusPill tone={status.remote_processing ? 'warn' : 'ok'}>
                    {status.remote_processing ? 'Remote processing' : 'Local processing'}
                  </StatusPill>
                  <StatusPill tone="neutral">Raw audio not stored</StatusPill>
                </div>
                <p className="small-note">{status.disclosure}</p>
                <dl className="detail-list">
                  <div>
                    <dt>Modes</dt>
                    <dd>{status.modes.map(modeLabel).join(', ')}</dd>
                  </div>
                  <div>
                    <dt>Languages</dt>
                    <dd>{status.languages.map(languageLabel).join(', ')}</dd>
                  </div>
                  <div>
                    <dt>VAD</dt>
                    <dd>
                      {status.vad.name} ({status.vad.licence}) ·{' '}
                      <StatusPill tone={status.vad.available ? 'ok' : 'bad'}>
                        {status.vad.available ? 'available' : 'unavailable'}
                      </StatusPill>
                      <span className="path-text">{status.vad.detail}</span>
                    </dd>
                  </div>
                  <div>
                    <dt>Limits</dt>
                    <dd>
                      Utterance {status.limits.max_utterance_seconds}s · TTS{' '}
                      {status.limits.max_tts_chars} chars · interim{' '}
                      {status.limits.interim_interval_ms} ms · min confidence{' '}
                      {status.limits.min_confidence}
                    </dd>
                  </div>
                </dl>
              </>
            ) : (
              <p className="muted">Voice status is unavailable.</p>
            )}
          </article>

          {status && (
            <>
              <article className="card">
                <h2>Speech-to-text providers</h2>
                <p className="muted small-note voice-tight">
                  Routes: EN [{status.stt.routes.en.join(' → ') || 'none'}], TE [
                  {status.stt.routes.te.join(' → ') || 'none'}], Tenglish [
                  {status.stt.routes.tenglish.join(' → ') || 'none'}]
                </p>
                <ul className="voice-provider-list">
                  {status.stt.providers.map((provider) => (
                    <li key={provider.id} className="voice-provider">
                      <div className="voice-provider-head">
                        <strong>{provider.name}</strong>
                        <StatusPill tone={provider.available ? 'ok' : 'bad'}>
                          {provider.available ? 'available' : 'unavailable'}
                        </StatusPill>
                      </div>
                      <div className="muted small-note voice-tight">{provider.detail}</div>
                      <div className="small-note voice-tight">{providerSummary(provider)}</div>
                    </li>
                  ))}
                </ul>
              </article>

              <article className="card">
                <h2>Text-to-speech providers</h2>
                <p className="muted small-note voice-tight">
                  Routes: EN [{status.tts.routes.en?.join(' → ') || 'none'}], TE [
                  {status.tts.routes.te?.join(' → ') || 'none'}]
                </p>
                <ul className="voice-provider-list">
                  {status.tts.providers.map((provider) => (
                    <li key={provider.id} className="voice-provider">
                      <div className="voice-provider-head">
                        <strong>{provider.name}</strong>
                        <StatusPill tone={provider.available ? 'ok' : 'bad'}>
                          {provider.available ? 'available' : 'unavailable'}
                        </StatusPill>
                      </div>
                      <div className="muted small-note voice-tight">{provider.detail}</div>
                      <div className="small-note voice-tight">{providerSummary(provider)}</div>
                    </li>
                  ))}
                </ul>
                {status.evaluation?.note && (
                  <p className="muted small-note">
                    Evaluation: {status.evaluation.note}
                    {status.evaluation.report ? ` See ${status.evaluation.report}.` : ''}
                  </p>
                )}
              </article>
            </>
          )}

          <article className="card">
            <h2>Voice command examples</h2>
            <ul className="roadmap-list voice-command-list">
              <li>“Create task about the latest battery research”</li>
              <li>“Start task task-1” / “Pause task task-1” / “Cancel task task-1”</li>
              <li>“Approve task-1 because the source is reliable”</li>
              <li>“Reject task-2 because it looks risky”</li>
              <li>“Select task task-3”, then “Start task” (uses the selected task)</li>
              <li>Romanized Telugu: “pause cheyyi task-1”, “approve cheyyandi task-1”, “kotha task …”</li>
            </ul>
            <p className="muted small-note">
              Task changes require an explicit task or approval id, or a task selected in the session.
              Approvals and task changes use the same backend endpoints and audit log as typed
              commands. Unclear speech never changes task state.
            </p>
          </article>
        </aside>
      </div>
    </section>
  );
}
