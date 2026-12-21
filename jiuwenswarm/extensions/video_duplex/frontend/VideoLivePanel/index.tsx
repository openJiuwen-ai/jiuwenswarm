import { quietScreenPickerReason } from '../duplexNoticePolicy';
import { startDuplexReceiptLease } from '../duplexReceiptLease';
import { DuplexFailureState, ApplicationFailureError, type DuplexFailure, type DuplexDomain } from '../duplexFailure';
import { TASK_ACCEPTED_INSTRUCTIONS } from './taskPrompts';
import { informationInteraction } from './taskInteraction';
import { getTaskFullDuplexRuntimeSnapshot, getTaskFullDuplexRun, answerDuplexQuestion } from '../taskFullDuplexRuntimeStore';
import {
  forwardRef,
  useCallback,
  useEffect,
  useImperativeHandle,
  useRef,
  useState,
} from 'react';
import { useTranslation } from 'react-i18next';
import { webClient, webRequest } from '../../../../channels/web/frontend/src/services/webClient';
import { createRealtimeDuplexSession, RealtimeDuplexSession } from './realtimeDuplexSession';
import { isVideoSourceReady, RealtimeVideoFrameScheduler, waitForFirstVideoFrame } from './videoSource';
import { captureVideoFrame, FrameEncoder } from './frameEncoding';
import { setDuplexVoicePhase } from '../duplexAudioMeter';
import { duplexErrorDetail } from '../duplexErrorDetail';
import { screenCaptureFailure } from '../screenCaptureFailure';
import { reportedRuntimeState } from './runtimeState';
import {
  AgentAction,
  SearchJobPayload,
  SearchJobState,
  VideoSessionConfig,
} from './types';
import './VideoLivePanel.css';

type VideoSource = 'screen' | null;
interface CapturedFrame {
  data_url: string;
  source_id: string;
}

interface ScreenSource {
  id: string;
  name: string;
  stream: MediaStream;
}

const FRAME_INTERVAL_MS = 500;
const MAX_FRAMES = 6;
const MAX_SCREENS = 4;
const SCREEN_PREVIEW_FRAME_RATE = 30;

function cleanAssistantText(text: string): string {
  return text
    .replace(/<think>[\s\S]*?<\/think>/gi, '')
    .replace(/<\/?think>/gi, '')
    .replace(/<tags>[\s\S]*?<\/tags>/gi, '')
    .trim();
}

function isUsefulTranscript(text: string): boolean {
  return text.replace(/[^\p{L}\p{N}]/gu, '').length >= 2;
}

export interface VideoLivePanelHandle {
  getDiagnosticState?: (domain: DuplexDomain) => string;
  observeTaskReceipt: (payload: SearchJobPayload) => void;
  startScreenDuplex: (searchSessionId?: string, shareScreen?: boolean) => Promise<boolean>;
  stop: () => void;
  setMicrophoneMuted: (muted: boolean) => void;
  setSpeakerMuted: (muted: boolean) => void;
  stopScreenSharing: () => void;
  startScreenSharing: () => Promise<void>;
  deliverToolResult: (payload: SearchJobPayload) => void;
  deliverQuestion: (payload: SearchJobPayload) => void;
  /** Projection of the native question queue; lifecycle stays in the chat store. */
  deliverChatApproval: (interaction: { request_id: string; duplexJobId?: string; state: string; source?: string; questions?: unknown[] }) => void;
  deliverTaskInteraction: (payload: SearchJobPayload) => void;
}

interface VideoLivePanelProps {
  prepareConversation?: (text?: string) => Promise<string | undefined>;
  onConversationItem?: (role: 'user' | 'assistant', text: string, presentation?: 'tool_result') => void;
  onAssistantStream?: (update: { streamId: string; content: string; final: boolean }) => void;
  onRuntimeState?: (state: 'idle' | 'starting' | 'active') => void;
  onFailure?: (failure: DuplexFailure) => void;
  onScreenSharingChange?: (sharing: boolean) => void;
  onCoreAgentProgress?: (event: 'started' | 'progress' | 'completed' | 'failed', payload: SearchJobPayload) => void;
}

export const SCREEN_SHARE_UNSUPPORTED_NOTICE = '当前环境不支持屏幕共享，已仅开启语音';
export const SCREEN_SHARE_NO_PERMISSION_NOTICE =
  '没有屏幕录制权限，已仅开启语音。请在“系统设置 > 隐私与安全性 > 屏幕与系统录音”中允许本应用后重试';
export const SCREEN_PICKER_TIMEOUT_ERROR = '系统选屏框 60 秒内未选择屏幕，已自动关闭';
// WebKit closes its system picker after 60 s and rejects with NotAllowedError,
// the same error as a user cancel; elapsed time is the only difference.
const SCREEN_PICKER_TIMEOUT_MS = 55_000;

/** The macOS desktop shell sets this to false when WKWebView has no screen picker (macOS < 14). */
function isDesktopScreenCaptureUnavailable(): boolean {
  return (window as { __JIUWEN_DESKTOP_SCREEN_CAPTURE__?: boolean }).__JIUWEN_DESKTOP_SCREEN_CAPTURE__ === false;
}

/** Chromium/Electron reject with "Permission denied by system" when macOS screen recording is off. */
function isScreenCaptureDeniedBySystem(error: unknown): boolean {
  return error instanceof DOMException && error.name === 'NotAllowedError' && /system/i.test(error.message);
}

function isScreenCaptureUnsupported(error: unknown): boolean {
  if (error instanceof DOMException && error.name === 'NotSupportedError') return true;
  const name = (error as { name?: unknown } | null)?.name;
  const message = (error as { message?: unknown } | null)?.message;
  return name === 'NotSupportedError' || (typeof message === 'string' && /not supported/i.test(message));
}

export const VideoLivePanel = forwardRef<VideoLivePanelHandle, VideoLivePanelProps>(function VideoLivePanel(
  { prepareConversation, onConversationItem, onAssistantStream, onRuntimeState, onFailure, onCoreAgentProgress, onScreenSharingChange },
  ref,
) {
  const { t } = useTranslation();
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const screenStreamsRef = useRef<Map<string, MediaStream>>(new Map());
  const screenVideoRefs = useRef<Map<string, HTMLVideoElement>>(new Map());
  const framesRef = useRef<CapturedFrame[]>([]);
  const duplexRef = useRef<RealtimeDuplexSession | null>(null);
  const startingRealtimeRef = useRef<Promise<void> | null>(null);
  const searchSessionRef = useRef('');
  const conversationSearchSessionRef = useRef('');
  const conversationPreparationsRef = useRef(new Map<string, Promise<string | undefined>>());
  const mediaGenerationRef = useRef(0);
  const mediaToolCallIdsRef = useRef(new Set<string>());
  const mediaTaskIdsRef = useRef(new Set<string>());
  const renewingRealtimeRef = useRef(false);
  const renewalResultsRef = useRef(new Map<string, SearchJobPayload>());
  const searchJobsRef = useRef<Map<string, SearchJobState>>(new Map());
  const pendingScreenAutostartRef = useRef(false);
  const wasDuplexRunningRef = useRef(false);
  const restartRealtimeRef = useRef<() => Promise<void>>(async () => {});
  const microphoneMutedRef = useRef(false);
  const speakerMutedRef = useRef(false);

  const [source, setSource] = useState<VideoSource>(null);
  const [screens, setScreens] = useState<ScreenSource[]>([]);
  const [isPlaying, setIsPlaying] = useState(false);
  const [failure, setFailure] = useState<DuplexFailure | null>(null);
  const failureState = useRef(new DuplexFailureState(undefined, value => setFailure(current => current?.id === value.id ? value : current)));
  const showStructuredFailure = (value: DuplexFailure) => setFailure(current => value.revision && current?.id !== value.id ? current : value);
  const showFailure = (domain: Parameters<DuplexFailureState['failure']>[0], operation: string, cause: unknown, to?: string, correlation?: string) => {
    if (domain === 'runtime') failureState.current.transition('runtime',getTaskFullDuplexRuntimeSnapshot().state);
    const failure = failureState.current.failure(domain, operation, cause, to,undefined,correlation);
    reportRealtimeEvent('realtime_failure', { ...failure });
    showStructuredFailure(failure);
    return failure;
  };
  const [isRecording, setIsRecording] = useState(false);
  const [isRealtimeStarting, setIsRealtimeStarting] = useState(false);
  const reportRealtimeEvent = (event: string, details: Record<string, unknown> = {}) => {
    void webRequest(
      'video.realtime.telemetry',
      {
        event,
        client_time: new Date().toISOString(),
        search_session_id: searchSessionRef.current,
        ...details,
      },
      { timeoutMs: 5_000 },
    ).catch(() => undefined);
  };

  const stopModelTransport = (renewing = false) => {
    renewingRealtimeRef.current = renewing;
    if (!renewing) renewalResultsRef.current.clear();
    mediaGenerationRef.current += 1;
    startingRealtimeRef.current = null;
    mediaToolCallIdsRef.current.clear();
    if (!renewing) mediaTaskIdsRef.current.clear();
    duplexRef.current?.stop();
    duplexRef.current = null;
    if (!renewing) {
      microphoneMutedRef.current = false;
      speakerMutedRef.current = false;
    }
  };

  const resetVisualContext = () => {
    searchSessionRef.current = '';
    searchJobsRef.current.clear();
  };

  const prepareConversationInput = (text?: string): Promise<string | undefined> => {
    const key = text?.trim() || '';
    const pending = key ? conversationPreparationsRef.current.get(key)
      : [...conversationPreparationsRef.current.values()].at(-1);
    if (pending) return pending;
    const preparing = (async () => {
      if (!prepareConversation) return;
      const generation = mediaGenerationRef.current;
      const scope = await prepareConversation(text);
      if (generation !== mediaGenerationRef.current) throw new Error('全双工已关闭，本次输入未提交。');
      if (!scope) throw new Error('尚未收到有效用户输入，未提交工具调用。');
      conversationSearchSessionRef.current = scope;
      searchSessionRef.current = scope;
      return scope;
    })();
    conversationPreparationsRef.current.set(key, preparing);
    void preparing.finally(() => {
      if (conversationPreparationsRef.current.get(key) === preparing)
        conversationPreparationsRef.current.delete(key);
    }).catch(() => undefined);
    return preparing;
  };

  const appendChat = (role: 'user' | 'assistant', text: string, presentation?: 'tool_result') => {
    const normalized = text.trim();
    if (normalized) onConversationItem?.(role, normalized, presentation);
  };

  const rememberSearchJob = (job: AgentAction['search_job'], fallbackTurnId = '', currentMedia = true) => {
    const id = job?.id?.trim();
    if (!id) return;
    {
      onCoreAgentProgress?.('started', {
        ...job,
        job_id: id,
        status: job?.status === 'queued' ? 'queued' : 'running',
      });
    }
    if (!currentMedia || !searchSessionRef.current || job?.search_session_id !== searchSessionRef.current) return;
    const existing = searchJobsRef.current.get(id);
    if (existing?.status === 'queued' || existing?.status === 'failed') return;
    searchJobsRef.current.set(id, {
      id,
      searchSessionId: job?.search_session_id?.trim() || searchSessionRef.current,
      turnId: job?.turn_id?.trim() || fallbackTurnId || existing?.turnId,
      question: job?.question?.trim() || '',
      query: job?.query?.trim() || '',
      status: existing?.status === 'running' ? 'running' : job?.status === 'queued' ? 'waiting' : 'running',
      toolCallId: job?.tool_call_id?.trim() || existing?.toolCallId,
    });
  };

  const coreReceiptTokenRef = useRef('');

  const handleFinalRealtimeUserText = async (text: string) => {
    const transcript = text.trim();
    if (!isUsefulTranscript(transcript)) return;
    // Register the user item before asynchronous conversation binding. Assistant
    // callbacks must join the same native conversation after this item.
    appendChat('user', transcript);
    await prepareConversationInput(transcript);
    const turnId = crypto.randomUUID();
    reportRealtimeEvent('realtime_user_instruction_captured', {
      question: transcript,
      source: 'voice',
      turn_id: turnId,
    });
  };

  const acceptCompletedSearch = (payload: SearchJobPayload) => {
    if (!payload.job_id || payload.search_session_id !== searchSessionRef.current) return;
    const existing = searchJobsRef.current.get(payload.job_id);
    if (existing?.status === 'queued' || existing?.status === 'failed') {
      reportRealtimeEvent('search_result_duplicate_ignored', {
        job_id: payload.job_id,
        search_session_id: payload.search_session_id || '',
      });
      return;
    }
    const result = payload.display_result?.trim() || payload.result?.trim() || '';
    const question = payload.question?.trim() || existing?.question || '';
    reportRealtimeEvent('search_result_received', {
      job_id: payload.job_id,
      search_session_id: payload.search_session_id || '',
      question,
      query: payload.query?.trim() || existing?.query || '',
      result,
    });
    if (!result || !question) {
      reportRealtimeEvent('search_result_queue_failed', {
        job_id: payload.job_id,
        message: !result ? 'empty search result' : 'missing original question',
      });
      return;
    }
    const callId = payload.tool_call_id?.trim() || existing?.toolCallId;
    const turnId = payload.turn_id?.trim() || existing?.turnId;
    const realtimeBrief = payload.realtime_brief;
    if (!realtimeBrief?.summary?.trim()) {
      reportRealtimeEvent('search_result_queue_failed', {
        job_id: payload.job_id,
        message: 'missing Core voice receipt',
      });
      return;
    }
    const queued =
      duplexRef.current?.enqueueToolResult({
        jobId: payload.job_id,
        ...(turnId ? { turnId } : {}),
        question,
        brief: realtimeBrief,
        ...(callId && mediaToolCallIdsRef.current.has(callId) ? { callId } : {}),
      }) ||
      false;
    searchJobsRef.current.set(payload.job_id, {
      id: payload.job_id,
      searchSessionId: payload.search_session_id || existing?.searchSessionId || '',
      turnId,
      question,
      query: payload.query?.trim() || existing?.query || '',
      // The authoritative result is already visible; polling must not display it again.
      status: 'queued',
      toolCallId: callId,
    });
    if (!queued) {
      reportRealtimeEvent('search_result_queue_failed', {
        job_id: payload.job_id,
        message: duplexRef.current ? 'tool result rejected' : 'realtime session unavailable',
      });
    }
  };

  const acceptFailedSearch = (payload: SearchJobPayload) => {
    if (!payload.job_id || payload.search_session_id !== searchSessionRef.current) return;
    const existing = searchJobsRef.current.get(payload.job_id);
    if (existing?.status === 'failed') return;
    const question = payload.question?.trim() || existing?.question || '';
    const callId = payload.tool_call_id?.trim() || existing?.toolCallId;
    const turnId = payload.turn_id?.trim() || existing?.turnId;
    const error = payload.error?.trim() || 'Jiuwen Core Agent failed';
    if (callId) {
      duplexRef.current?.enqueueToolResult({
        jobId: payload.job_id,
        ...(turnId ? { turnId } : {}),
        question: question || '此前委托任务',
        brief: {
          status: 'failed',
          result_kind: 'generic',
          summary: '任务处理失败，错误信息已经显示在界面中。',
          displayed_in_ui: true,
          response_mode: 'acknowledge',
          source: 'derived',
        },
        ...(mediaToolCallIdsRef.current.has(callId) ? { callId } : {}),
      });
    }
    searchJobsRef.current.set(payload.job_id, {
      id: payload.job_id,
      searchSessionId: payload.search_session_id || existing?.searchSessionId || '',
      turnId,
      question,
      query: payload.query?.trim() || existing?.query || '',
      status: 'failed',
      toolCallId: callId,
    });
  };

  const deliverTaskInteraction = (payload: SearchJobPayload) => {
    if (!searchSessionRef.current || payload.search_session_id !== searchSessionRef.current || !payload.job_id) return;
    const interaction = informationInteraction(payload);
    if (payload.replay && interaction?.state === 'pending') return;
    if (interaction) duplexRef.current?.enqueueQuestion(payload.job_id, interaction);
  };

  const coreReceiptsActive = isRecording || renewingRealtimeRef.current;

  // Subscribe to ordinary text/background Core replies only for this media run.
  // Delegated tasks keep their existing TaskService receipt path.
  useEffect(() => {
    const scope = searchSessionRef.current;
    if (!coreReceiptsActive || !scope.startsWith('task-duplex:')) return;
    const token = crypto.randomUUID();
    coreReceiptTokenRef.current = token;
    let stopped = false;
    const subscribe = (action: 'start' | 'renew' | 'stop') => webRequest('video.core.subscribe', {
      search_session_id: scope, token, action,
    });
    const off = webClient.on<SearchJobPayload & { subscription_token?: string }>('video.core.result', ({ payload }) => {
      if (stopped || coreReceiptTokenRef.current !== token || payload.subscription_token !== token) return;
      if (payload.search_session_id !== searchSessionRef.current) return;
      if (renewingRealtimeRef.current && payload.job_id) {
        renewalResultsRef.current.set(payload.job_id, payload);
        return;
      }
      acceptCompletedSearch(payload);
    });
    const stopLease = startDuplexReceiptLease(subscribe, showStructuredFailure);
    return () => {
      stopped = true;
      if (coreReceiptTokenRef.current === token) coreReceiptTokenRef.current = '';
      off();
      stopLease();
    };
  }, [coreReceiptsActive]);

  const releaseSource = useCallback(() => {
    framesRef.current = [];
    setIsPlaying(false);
  }, []);

  const releaseScreens = useCallback((updateState = true) => {
    failureState.current.transition('screen', 'stopped');
    screenStreamsRef.current.forEach((stream) => {
      stream.getTracks().forEach((track) => track.stop());
    });
    screenStreamsRef.current.clear();
    screenVideoRefs.current.clear();
    if (updateState) setScreens([]);
  }, []);

  const stopImageSharing = (cause: string) => {
    // Stop capture only. Keep the microphone, task subscriptions and live conversation intact.
    pendingScreenAutostartRef.current = false;
    releaseScreens();
    releaseSource();
    setSource(null);
    showFailure('screen', 'configure_image', cause, 'stopped');
  };

  const resetSource = () => {
    stopModelTransport();
    setIsRecording(false);
    releaseScreens();
    releaseSource();
    setSource(null);
    resetVisualContext();
    setFailure(null);
  };


  useEffect(
    () => () => {
      stopModelTransport();
      releaseScreens(false);
      releaseSource();
    },
    [releaseScreens, releaseSource],
  );

  useEffect(() => {
    if (!isPlaying) return;

    let cancelled = false;
    let captureInFlight = false;
    let captureFailed = false;

    const frameEncoder = new FrameEncoder();

    const captureVideo = async (video: HTMLVideoElement, sourceId: string): Promise<CapturedFrame | null> => {
      const canvas = canvasRef.current;
      if (!canvas || !imageInputEnabledRef.current) return null;
      const frame = await captureVideoFrame(frameEncoder, video, canvas, sourceId, () => cancelled);
      if (!frame) return null;
      return {
        data_url: frame.dataUrl,
        source_id: sourceId,
      };
    };

    const capture = async () => {
      if (captureInFlight || cancelled) return;
      captureInFlight = true;
      const captured: CapturedFrame[] = [];
      try {
        if (source === 'screen') {
          for (const screen of screens) {
            if (cancelled) break;
            const video = screenVideoRefs.current.get(screen.id);
            if (!video) continue;
            const frame = await captureVideo(video, screen.id);
            if (frame) captured.push(frame);
          }
        }
        if (cancelled || captured.length === 0) return;
        captureFailed = false;
        framesRef.current.push(...captured);
        if (framesRef.current.length > MAX_FRAMES) {
          framesRef.current.splice(0, framesRef.current.length - MAX_FRAMES);
        }
      } catch (captureError) {
        if (!cancelled && !captureFailed) showFailure('screen', 'encode_frame', captureError);
        captureFailed = true;
      } finally {
        captureInFlight = false;
      }
    };

    void capture();
    const timer = window.setInterval(() => void capture(), FRAME_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [isPlaying, screens, source]);

  const removeScreen = useCallback((screenId: string) => {
    const stream = screenStreamsRef.current.get(screenId);
    stream?.getTracks().forEach((track) => track.stop());
    screenStreamsRef.current.delete(screenId);
    screenVideoRefs.current.delete(screenId);
    framesRef.current = framesRef.current.filter((frame) => frame.source_id !== screenId);
    setScreens((current) => {
      const next = current.filter((screen) => screen.id !== screenId);
      if (next.length === 0) {
        failureState.current.transition('screen', 'stopped');
        setSource(null);
        setIsPlaying(false);
      } else {
      }
      return next;
    });
  }, []);

  /**
   * `unsupported` means this runtime cannot capture the screen at all (e.g. the
   * Windows desktop WebView rejects getDisplayMedia with "Not supported", #5283).
   * With `allowUnsupported` the caller handles that case instead of an error.
   */
  const imageInputEnabledRef = useRef(true);
  const screenFallbackNoticeRef = useRef(SCREEN_SHARE_UNSUPPORTED_NOTICE);
  const startScreen = async (allowUnsupported = false): Promise<boolean | 'unsupported'> => {
    if (failureState.current.current('screen') === 'unknown') failureState.current.transition('screen', screens.length ? 'capturing' : 'idle');
    if (!imageInputEnabledRef.current) {
      stopImageSharing('image not configured');
      return false;
    }
    screenFallbackNoticeRef.current = SCREEN_SHARE_UNSUPPORTED_NOTICE;
    if (duplexRef.current?.supportsImageInput === false) {
      stopImageSharing(`image input unsupported: ${t('videoLive.screenCapture.imagePreviouslyRejected')}`);
      return false;
    }
    if (screens.length >= MAX_SCREENS) {
      showFailure('screen', 'getDisplayMedia', `screen_limit=${MAX_SCREENS}`);
      return false;
    }
    if (!navigator.mediaDevices?.getDisplayMedia || isDesktopScreenCaptureUnavailable()) {
      if (allowUnsupported) return 'unsupported';
      showFailure('screen', 'getDisplayMedia', 'screen capture unsupported');
      return false;
    }

    setFailure(null);
    failureState.current.transition('screen', 'permission');
    const captureStartedAt = performance.now();
    const captureId = `screen-${Date.now()}`;
    let captureStage = 'getDisplayMedia';
    const captureContext = JSON.stringify({
      capture_id: captureId,
      user_agent: navigator.userAgent,
      secure_context: window.isSecureContext,
      document_focused: document.hasFocus(),
      user_activation: navigator.userActivation?.isActive,
      existing_screens: screens.length,
    });
    reportRealtimeEvent('realtime_screen_capture_requested', { raw_event: captureContext });
    try {
      const stream = await navigator.mediaDevices.getDisplayMedia({
        video: {
          displaySurface: 'monitor',
          frameRate: {
            ideal: SCREEN_PREVIEW_FRAME_RATE,
            max: SCREEN_PREVIEW_FRAME_RATE,
          },
        },
        audio: false,
      });
      captureStage = 'videoTrack';
      const track = stream.getVideoTracks()[0];
      if (!track) {
        stream.getTracks().forEach((item) => item.stop());
        throw new Error('没有获得屏幕画面。');
      }

      captureStage = 'attachStream';

      const screenId =
        typeof crypto.randomUUID === 'function'
          ? crypto.randomUUID()
          : `screen-${Date.now()}-${Math.random().toString(16).slice(2)}`;
      const name = track.label.trim() || `屏幕 ${screens.length + 1}`;
      screenStreamsRef.current.set(screenId, stream);
      setScreens((current) => [...current, { id: screenId, name, stream }]);
      setSource('screen');
      failureState.current.transition('screen', 'capturing');
      setIsPlaying(true);
      track.addEventListener('ended', () => removeScreen(screenId), {
        once: true,
      });
      return true;
    } catch (screenError) {
      const { errorType, nativeMessage, reasonKey } = screenCaptureFailure(screenError);
      const elapsedMs = Math.round(performance.now() - captureStartedAt);
      const message = t('videoLive.screenCapture.failed', {
        reason: t(`videoLive.screenCapture.${reasonKey}`),
        errorType, nativeMessage, stage: captureStage, elapsedMs, captureId,
      });
      reportRealtimeEvent('realtime_screen_capture_failed', {
        error_type: errorType, message, latency_ms: elapsedMs, raw_event: captureContext,
      });
      const quiet = captureStage === 'getDisplayMedia'
        ? quietScreenPickerReason(screenError,elapsedMs,SCREEN_PICKER_TIMEOUT_MS) : null;
      if (quiet) {
        reportRealtimeEvent('realtime_screen_notice_suppressed',{reason:quiet,error_type:errorType});
        return false;
      }
      if (isScreenCaptureDeniedBySystem(screenError)) {
        if (allowUnsupported) {
          screenFallbackNoticeRef.current = SCREEN_SHARE_NO_PERMISSION_NOTICE;
          return 'unsupported';
        }
        showFailure('screen', captureStage, screenError);
      } else if ((errorType === 'NotAllowedError' || errorType === 'AbortError')
        && elapsedMs >= SCREEN_PICKER_TIMEOUT_MS) {
        showFailure('screen', captureStage, duplexErrorDetail(screenError, { code: 'SCREEN_PICKER_TIMEOUT' }));
      } else if (errorType !== 'NotAllowedError' && errorType !== 'AbortError'
        && allowUnsupported && isScreenCaptureUnsupported(screenError)) {
        return 'unsupported';
      } else {
        showFailure('screen', captureStage, screenError);
      }
      return false;
    }
  };

  const startRealtime = async () => {
    if (duplexRef.current) return;
    if (startingRealtimeRef.current) return startingRealtimeRef.current;
    const mediaGeneration = mediaGenerationRef.current;
    const run = getTaskFullDuplexRun();
    const start = (async () => {
      setIsRealtimeStarting(true);
      reportRealtimeEvent('realtime_start_clicked', {
        source: source || 'none',
        frame_count: framesRef.current.length,
      });
      if (source) {
        setFailure(null);
        reportRealtimeEvent('realtime_first_frame_waiting', { source });
        const sourceReady = () =>
          isVideoSourceReady({
            source,
            screens,
            screenStreams: screenStreamsRef.current,
          });
        const firstFrameReady = await waitForFirstVideoFrame(sourceReady, () => framesRef.current.length > 0);
        if (mediaGeneration !== mediaGenerationRef.current) return;
        if (!firstFrameReady) {
          showFailure('screen', 'first_frame', 'first_frame_unavailable');
          setIsRealtimeStarting(false);
          reportRealtimeEvent('realtime_start_blocked_no_frames', { source });
          return;
        }
        reportRealtimeEvent('realtime_first_frame_ready', {
          source,
          frame_count: framesRef.current.length,
        });
      }
      setFailure(null);
      reportRealtimeEvent('realtime_config_requested');
      let startupStage = 'video.realtime.config';
      failureState.current.transition('connection', 'configuring');
      try {
        searchSessionRef.current = conversationSearchSessionRef.current || searchSessionRef.current || crypto.randomUUID();
        const config = await webRequest<VideoSessionConfig>('video.realtime.config', {
          search_session_id: searchSessionRef.current,
        });
        if (mediaGeneration !== mediaGenerationRef.current) return;
        imageInputEnabledRef.current = config.image_input_enabled !== false;
        if (!imageInputEnabledRef.current && screenStreamsRef.current.size) {
          stopImageSharing('image not configured');
        }
        if (config.provider === 'qwen_omni') {
          reportRealtimeEvent('qwen_local_asr_disabled', {
            reason: 'using_qwen_native_input_audio_transcription',
          });
        }
        reportRealtimeEvent('realtime_config_received', {
          model: config.model,
          provider: config.provider || 'realtime',
        });
        const frameInterval = RealtimeDuplexSession.frameIntervalMs(config.provider);
        if (frameInterval === null) {
          throw new Error(t('videoLive.realtimeProviderUnavailable'));
        }
        const videoFrames = new RealtimeVideoFrameScheduler(frameInterval);
        failureState.current.transition('connection', 'initializing');
        startupStage = 'realtime_session_create';
        const session = createRealtimeDuplexSession(
          {
            provider: config.provider,
            model: config.model,
            url: config.url || '',
            voice: config.voice,
            tools: config.tools,
            replyLanguage: config.reply_language,
            restoreInstructions: config.context_restore?.instructions,
          },
          {
            getVideoFrame: () => {
              const frame = videoFrames.take(framesRef.current);
              return frame?.data_url.split(',', 2)[1] || null;
            },
            onAssistantText: (text, final, toolJobId, responseId) => {
              const visibleText = cleanAssistantText(text);
              if (final && visibleText) reportRealtimeEvent('task_trace_assistant_final', {
                text: visibleText, job_id: toolJobId, response_id: responseId,
              });
              if (final && toolJobId) {
                searchJobsRef.current.delete(toolJobId);
              }
              if (onAssistantStream && responseId) {
                onAssistantStream({
                  streamId: responseId,
                  content: visibleText,
                  final,
                });
                return;
              }
              if (!visibleText) return;
              if (final) appendChat('assistant', cleanAssistantText(visibleText));
            },
            onUserText: (text, final) => {
              if (final) {
                reportRealtimeEvent('task_trace_user_transcript', { text });
                void handleFinalRealtimeUserText(text).catch((error) => {
                  if (mediaGeneration === mediaGenerationRef.current)
                    showFailure('runtime', 'create_conversation', error);
                });
              }
            },
            onState: (state) => {
              if (duplexRef.current !== session) return;
              setDuplexVoicePhase(state);
              if (state === 'closed') {
                renewingRealtimeRef.current = false;
                renewalResultsRef.current.clear();
                duplexRef.current = null;
                mediaGenerationRef.current += 1;
                mediaToolCallIdsRef.current.clear();
                mediaTaskIdsRef.current.clear();
                searchSessionRef.current = '';
                setIsRealtimeStarting(false);
              }
              setIsRecording(state !== 'closed');
              if (state === 'listening') {
                failureState.current.transition('connection', 'ready');
                setIsRealtimeStarting(false);
                renewingRealtimeRef.current = false;
                const pending = [...renewalResultsRef.current.values()];
                renewalResultsRef.current.clear();
                for (const payload of pending) {
                  if (payload.status === 'failed') acceptFailedSearch(payload);
                  else acceptCompletedSearch(payload);
                }
              }
            },
            onFailure: (value) => {
              if (duplexRef.current === session) showStructuredFailure({ ...value, scope: { run } });
            },
            onImageInputUnsupported: (reason) => {
              if (mediaGeneration === mediaGenerationRef.current) stopImageSharing(`image input unsupported: ${reason}`);
            },
            onIdleTimeout: () => {
              if (duplexRef.current !== session) return;
              // Keep the conversation, shared video and controller alive while
              // replacing Qwen's expired connection. Config reload restores
              // current history; old socket call IDs must not cross sessions.
              duplexRef.current = null;
              stopModelTransport(true);
              session.stop();
              setIsRecording(false);
              setIsRealtimeStarting(true);
              const generation = mediaGenerationRef.current;
              void Promise.resolve().then(() => {
                // Cancel/replacement during renewal must never reopen the mic.
                if (generation === mediaGenerationRef.current) return restartRealtimeRef.current();
              });
            },
            onFunctionCall: (call) => {
              if (mediaGeneration !== mediaGenerationRef.current) return;
              mediaToolCallIdsRef.current.add(call.callId);
              let searchSessionId = '';
              const latestInstruction = {text: call.originalInstruction || call.task, turnId: call.inputId || ''};
              const originalInstruction = latestInstruction.text.trim();
              const toolArguments = call.parameters as { job_id?: string };
              failureState.current.transition('task', 'submitting');
              const operation = (async () => {
                await prepareConversationInput(call.originalInstruction);
                if (mediaGeneration !== mediaGenerationRef.current) throw new Error('全双工连接已更换。');
                searchSessionId = searchSessionRef.current;
                reportRealtimeEvent('realtime_tool_call_forwarding', {
                  name: call.name,
                  call_id: call.callId,
                  job_id: toolArguments.job_id,
                  search_session_id: searchSessionId,
                  question: originalInstruction,
                  task: call.task,
                  turn_id: latestInstruction.turnId,
                });
                return searchSessionId.startsWith('task-duplex:')
                  && (call.name === 'jiuwen_form_answer' || call.name === 'jiuwen_task_answer')
                  ? answerDuplexQuestion(searchSessionId.replace(/^task-duplex:/, ''), call.name, toolArguments)
                      .then((tool_result) => ({ tool_result }))
                  : webRequest<AgentAction & { call_id?: string; tool_result?: unknown }>(
                  'video.realtime.tool',
                  {
                    name: call.name,
                    call_id: call.callId,
                    arguments: JSON.stringify(call.parameters),
                    question: originalInstruction,
                    turn_id: latestInstruction.turnId,
                    search_session_id: searchSessionId,
                    frame_data_url: framesRef.current.at(-1)?.data_url || '',
                  },
                  { timeoutMs: 0 },
                );
              })();
              void operation.then(async (action: AgentAction & { tool_result?: unknown }) => {
                  const answerIntent = (action.tool_result as { interaction_answer?: Record<string, unknown> } | undefined)?.interaction_answer;
                  if (answerIntent && searchSessionId.startsWith('task-duplex:')) {
                    if (mediaGeneration !== mediaGenerationRef.current) return;
                    action = { ...action, tool_result: await answerDuplexQuestion(
                      searchSessionId.replace(/^task-duplex:/, ''), 'jiuwen_task_answer', answerIntent,
                    ) };
                  }
                  reportRealtimeEvent('realtime_tool_call_receipt', {
                    name: call.name, call_id: call.callId,
                    job_id: action.search_job?.id || '',
                    decision: (action.tool_result as {state?: string})?.state === 'rejected' ? 'rejected' : 'accepted',
                  });
                  if (action.tool_result !== undefined) {
                    const successor = (action.tool_result as {successor_id?: string}).successor_id;
                    if (successor && mediaGeneration === mediaGenerationRef.current) mediaTaskIdsRef.current.add(successor);
                    if (mediaGeneration === mediaGenerationRef.current)
                      session.enqueueOperationResult(call.callId, action.tool_result);
                    return;
                  }
                  const jobId = action.search_job?.id?.trim() || '';
                  if (!jobId) throw new Error('Jiuwen Core Agent did not create a search job');
                  if (mediaGeneration === mediaGenerationRef.current) mediaTaskIdsRef.current.add(jobId);
                  if (mediaGeneration === mediaGenerationRef.current) {
                    session.enqueueOperationResult(call.callId, {
                      state: 'accepted', job_id: jobId, status: action.search_job?.status,
                      accepted_instruction: action.search_job?.question || originalInstruction,
                      message: TASK_ACCEPTED_INSTRUCTIONS,
                    });
                  }
                  rememberSearchJob(
                    action.search_job,
                    latestInstruction.turnId,
                    mediaGeneration === mediaGenerationRef.current,
                  );
                })
                .catch((toolError) => {
                  const message = toolError instanceof Error ? toolError.message : 'Jiuwen Core Agent request failed';
                  if (mediaGeneration !== mediaGenerationRef.current) return;
                  reportRealtimeEvent('realtime_tool_call_receipt', {
                    name: call.name, call_id: call.callId, decision: 'rejected', message,
                  });
                  // The model can emit a tool call just before its matching transcript is bound.
                  // This local race is retryable and must not surface as a failed task to the user.
                  const awaitingInputBinding = message === '尚未收到有效用户输入，未提交工具调用。';
                  const cardAlreadyClosed = call.name === 'jiuwen_form_answer'
                    && message === 'This card is no longer pending; query again';
                  const quietRecoverableRejection = awaitingInputBinding || cardAlreadyClosed;
                  // Missing form fields are recoverable through the model's follow-up question.
                  if (!quietRecoverableRejection && (call.name !== 'jiuwen_form_answer' || message !== 'Answer every observed question exactly once')) {
                    const pending = showFailure('task', call.name, duplexErrorDetail(toolError, {
                      stage: 'tool_receipt', name: call.name, call_id: call.callId,
                    }),undefined,toolArguments.job_id ? `job:${toolArguments.job_id}` : `call:${call.callId}`);
                    if (pending.resolution === 'waiting' && searchSessionId) {
                      // Read the task ledger; do not repeat a possibly accepted tool call.
                      void webRequest<{jobs:SearchJobPayload[]}>('video.search.list',{
                        search_session_id:searchSessionId,offset:0,
                      },{timeoutMs:5_000}).then(snapshot=>{
                        if (mediaGeneration !== mediaGenerationRef.current) return;
                        const receipt = snapshot.jobs.find(job=>toolArguments.job_id ? job.job_id===toolArguments.job_id : job.tool_call_id===call.callId);
                        if (receipt?.status) failureState.current.transition('task',receipt.status,toolArguments.job_id ? `job:${toolArguments.job_id}` : `call:${call.callId}`);
                      }).catch(()=>undefined);
                    }
                  }
                  session.enqueueOperationResult(call.callId, {
                    state: 'rejected', retryable: awaitingInputBinding, error: message,
                  });
                });
            },
            onDiagnostic: (event) => {
              void webRequest('video.realtime.telemetry', {
                ...event, search_session_id: searchSessionRef.current,
              }, {
                timeoutMs: 5_000,
              }).catch(() => undefined);
            },
          },
          () => reportRealtimeEvent('realtime_start_unsupported_browser'),
        );
        failureState.current.transition('connection', 'connecting');
        startupStage = 'realtime_session_start';
        duplexRef.current = session;
        session.setMicrophoneMuted(microphoneMutedRef.current);
        session.setSpeakerMuted(speakerMutedRef.current);
        await session.start();
        if (duplexRef.current === session) {
          session.setMicrophoneMuted(microphoneMutedRef.current);
          session.setSpeakerMuted(speakerMutedRef.current);
        }
      } catch (realtimeError) {
        if (mediaGeneration !== mediaGenerationRef.current) return;
        const captured = realtimeError instanceof ApplicationFailureError ? realtimeError.failure as DuplexFailure
          : failureState.current.failure('connection', startupStage, realtimeError, 'closed');
        const failedSession = duplexRef.current;
        stopModelTransport();
        setIsRecording(false);
        setIsRealtimeStarting(false);
        searchSessionRef.current = '';
        searchJobsRef.current.clear();
        const message = duplexErrorDetail(realtimeError, { stage: startupStage });
        reportRealtimeEvent('realtime_start_failed', { message, error_type: realtimeError instanceof Error ? realtimeError.name : 'UnknownError' });
        const successor = failedSession?.getDiagnosticState(captured.domain);
        showStructuredFailure({ ...captured,
          ...(successor && successor !== 'unknown' ? { to: successor, transitionConfirmed: true } : {}),
          scope: { run },
        });
      }
    })();
    startingRealtimeRef.current = start;
    try {
      await start;
    } finally {
      if (startingRealtimeRef.current === start) startingRealtimeRef.current = null;
    }
  };
  restartRealtimeRef.current = startRealtime;

  const stopRealtime = (preserveTasks = false) => {
    const scope = searchSessionRef.current;
    stopModelTransport();
    if (preserveTasks) searchSessionRef.current = scope;
    else {
      searchSessionRef.current = '';
      searchJobsRef.current.clear();
    }
    setIsRecording(false);
    setIsRealtimeStarting(false);
  };

  useEffect(() => {
    if (!pendingScreenAutostartRef.current || !isPlaying) return;
    if (source !== 'screen' || screens.length === 0) return;
    pendingScreenAutostartRef.current = false;
    void startRealtime();
  }, [isPlaying, screens, source]);

  useEffect(() => {
    const unsubscribe = webClient.onStateChange((state) => {
      if (!isRecording && !isRealtimeStarting) return;
      if (state !== 'closed' && state !== 'reconnecting') return;
      showFailure('connection', 'gateway_closed', state, 'closed');
      stopRealtime(true);
    });
    return () => {
      unsubscribe();
    };
  }, [isRecording, isRealtimeStarting, onCoreAgentProgress]);

  useEffect(() => {
    const running = isRealtimeStarting || isRecording;
    const wasRunning = wasDuplexRunningRef.current;
    if (wasRunning && !running) {
      releaseScreens();
      releaseSource();
      setSource(null);
    }
    wasDuplexRunningRef.current = running;
    const runtimeState = reportedRuntimeState(wasRunning, isRealtimeStarting, isRecording);
    if (runtimeState) onRuntimeState?.(runtimeState);
  }, [isRealtimeStarting, isRecording, onRuntimeState, releaseScreens, releaseSource]);

  useEffect(() => {
    if (failure) onFailure?.(failure);
  }, [failure, onFailure]);

  useEffect(() => {
    onScreenSharingChange?.(screens.length > 0);
  }, [screens.length, source, onScreenSharingChange]);

  useImperativeHandle(ref, () => ({
    getDiagnosticState: domain => {
      const observed = duplexRef.current?.getDiagnosticState(domain);
      return observed && observed !== 'unknown' ? observed : failureState.current.current(domain);
    },
    observeTaskReceipt: (payload) => {
      if (payload.search_session_id !== searchSessionRef.current) return;
      const callId = payload.tool_call_id || searchJobsRef.current.get(payload.job_id || '')?.toolCallId;
      if (payload.status && payload.job_id) failureState.current.transition('task',payload.status,`job:${payload.job_id}`);
      if (callId && mediaToolCallIdsRef.current.has(callId) && payload.status)
        failureState.current.transition('task',payload.status,`call:${callId}`);
    },
    startScreenDuplex: async (searchSessionId, shareScreen = true) => {
      conversationSearchSessionRef.current = searchSessionId || '';
      if (!shareScreen) {
        await startRealtime();
        return Boolean(duplexRef.current);
      }
      const result = await startScreen(true);
      if (result === 'unsupported') {
        // Fallback, not a root-cause fix: keep voice duplex usable when the
        // runtime cannot share the screen (#5283).
        pendingScreenAutostartRef.current = false;
        showFailure('screen', 'getDisplayMedia', screenFallbackNoticeRef.current);
        await startRealtime();
        return Boolean(duplexRef.current);
      }
      pendingScreenAutostartRef.current = result;
      return result;
    },
    stop: () => {
      pendingScreenAutostartRef.current = false;
      resetSource();
    },
    setMicrophoneMuted: (muted) => {
      microphoneMutedRef.current = muted;
      duplexRef.current?.setMicrophoneMuted(muted);
    },
    setSpeakerMuted: (muted) => {
      speakerMutedRef.current = muted;
      duplexRef.current?.setSpeakerMuted(muted);
    },
    startScreenSharing: async () => {
      await startScreen();
    },
    stopScreenSharing: () => {
      [...screenStreamsRef.current.keys()].forEach(removeScreen);
    },
    deliverTaskInteraction,
    deliverToolResult: (payload) => {
      deliverTaskInteraction(payload);
      if (!searchSessionRef.current || payload.search_session_id !== searchSessionRef.current) return;
      // The runtime delivers terminal events once. Hold them while replacing
      // Qwen's transport, including the interval spent fetching fresh config.
      if (renewingRealtimeRef.current) {
        const jobId = payload.job_id || '';
        if (!mediaTaskIdsRef.current.has(jobId)) return;
        if (payload.status === 'cancelled') {
          renewalResultsRef.current.delete(jobId);
          mediaTaskIdsRef.current.delete(jobId);
          searchJobsRef.current.delete(jobId);
        } else {
          renewalResultsRef.current.set(jobId, payload);
        }
        return;
      }
      // Old results stay in the chat; only calls belonging to this media run may be spoken.
      if (!duplexRef.current) return;
      if (!mediaTaskIdsRef.current.has(payload.job_id || '')
        && (!payload.tool_call_id || !mediaToolCallIdsRef.current.has(payload.tool_call_id))) return;
      const callId = payload.tool_call_id || searchJobsRef.current.get(payload.job_id || '')?.toolCallId;
      if (callId && payload.status) failureState.current.transition('task',payload.status,`call:${callId}`);
      if (payload.job_id && payload.status) failureState.current.transition('task',payload.status,`job:${payload.job_id}`);
      if (payload.status === 'cancelled') {
        if (payload.tool_call_id) duplexRef.current?.cancelToolTask(payload.job_id || '', payload.tool_call_id);
        searchJobsRef.current.delete(payload.job_id || '');
        return;
      }
      if (payload.status === 'failed') acceptFailedSearch(payload);
      else acceptCompletedSearch(payload);
    },
    deliverQuestion: (payload) => {
      // Headless panels have no task subscriptions, so the runtime forwards
      // pending questions and approval cards for the model to raise.
      if (!searchSessionRef.current || payload.search_session_id !== searchSessionRef.current) return;
      if (payload.job_id && payload.interaction) duplexRef.current?.enqueueQuestion(payload.job_id, payload.interaction);
    },
    deliverChatApproval: (interaction) => {
      const jobId = interaction.duplexJobId || '';
      duplexRef.current?.enqueueQuestion(jobId, { ...interaction, id: interaction.request_id } as never);
    },
  }));

    return (
      <div className="video-live-headless" aria-hidden="true">
        {screens.map((screen) => (
          <video
            key={screen.id}
            ref={(node) => {
              if (!node) {
                screenVideoRefs.current.delete(screen.id);
                return;
              }
              screenVideoRefs.current.set(screen.id, node);
              if (node.srcObject !== screen.stream) node.srcObject = screen.stream;
              void node.play().catch((playError) => {
                if (screenVideoRefs.current.get(screen.id) === node)
                  showFailure('screen', 'preview_play', playError);
              });
            }}
            autoPlay
            muted
            playsInline
          />
        ))}
        <canvas ref={canvasRef} />
      </div>
    );
});
