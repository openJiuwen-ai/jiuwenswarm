"""Connection-owned microphone streams, server VAD, and ordered utterance ASR."""

from __future__ import annotations

import asyncio
import base64
import logging
from uuid import uuid4

from agent_gateway.channel_manager.web import task_asr

from jiuwenswarm.common.speech import is_ignorable_asr_filler

from .input_audio import UtteranceSegmenter, pcm_wav

MAX_CHUNK_BYTES = 6_400  # Up to 200 ms of signed little-endian PCM16.
MAX_PENDING_UTTERANCES = 7  # Includes queued audio, running ASR, and unpublished results.
ASR_CONCURRENCY = 3
ASR_TIMEOUT_SECONDS = 60
BATCH_SIZE = 4
BATCH_WAIT_SECONDS = 1.5
MAX_PENDING_AUDIO_BYTES = 64_000
_VOICE_INPUT_RETRY = "VOICE_INPUT_RETRY"
_ASR_NOT_CONFIGURED = "ASR_NOT_CONFIGURED"
_ASR_CONFIG_ERROR = "Configure speech transcription in Settings > Voice before starting microphone streaming."
_ASR_CONFIG_DETAIL_KEY = "voiceStreaming.errors.asrNotConfigured"

logger = logging.getLogger(__name__)


def _has_asr_configuration() -> bool:
    return all(
        str(task_asr.read_env(key, "") or "").strip()
        for key in ("ASR_API_BASE", "ASR_MODEL_NAME")
    )


async def transcribe_utterance(pcm: bytes) -> str:
    # Gateway's one-shot ASR returns empty text for missing configuration.
    if not _has_asr_configuration():
        raise task_asr.TaskAsrError(_ASR_CONFIG_ERROR, _ASR_NOT_CONFIGURED)
    # Voice input uses Settings > Speech transcription.
    try:
        transcript = await task_asr.transcribe_task_audio({
            "audio_base64": base64.b64encode(pcm_wav(pcm)).decode("ascii"),
            "mime_type": "audio/wav",
        })
    except task_asr.TaskAsrError as exc:
        if exc.code == "ASR_EMPTY_TRANSCRIPT":
            return ""
        raise
    return "" if is_ignorable_asr_filler(transcript) else transcript.strip()


class _RetryableVoiceInputError(ValueError):
    """The operation can be retried on the same stream without duplicating audio."""


class VoiceInputStream:
    def __init__(self, channel, ws, session_id, startup_id):
        self.channel, self.ws = channel, ws
        self.session_id, self.startup_id = session_id, startup_id
        self.id = uuid4().hex
        self.closed = False
        self.listening = True
        self.audio_lock = asyncio.Lock()
        self.pending_audio_bytes = 0
        self.sequence = 0
        self.utterance = 0
        self.segmenter = None
        self.queue = asyncio.Queue(maxsize=MAX_PENDING_UTTERANCES)
        self.workers = []
        self.publisher = None
        self.results: dict[int, tuple[str, str | None]] = {}
        self.results_ready = asyncio.Event()
        self.next_utterance = 1
        self.initializing = None

    async def start(self):
        if self.initializing is None:
            self.initializing = asyncio.create_task(self.initialize())
        await asyncio.shield(self.initializing)

    async def initialize(self):
        self.segmenter = await asyncio.to_thread(UtteranceSegmenter)
        if self.closed:
            raise ValueError("Voice microphone stream has closed")
        self.workers = [asyncio.create_task(self.transcribe()) for _ in range(ASR_CONCURRENCY)]
        self.publisher = asyncio.create_task(self.publish_results())

    def envelope(self):
        return {"session_id": self.session_id, "stream_id": self.id}

    async def emit(self, event, **payload):
        if not self.closed:
            await self.channel.send_event(self.ws, event, {**self.envelope(), **payload})

    async def append(self, params):
        sequence, encoded = params.get("sequence"), params.get("audio_base64")
        if type(sequence) is not int or sequence < 0:
            raise ValueError("Out-of-order voice microphone audio")
        if not isinstance(encoded, str) or not 0 < len(encoded) <= 8_536:
            raise ValueError("Invalid voice audio chunk size")
        try:
            pcm = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise ValueError("Invalid voice PCM encoding") from None
        if not 0 < len(pcm) <= MAX_CHUNK_BYTES or len(pcm) % 2:
            raise ValueError("Expected mono PCM16 audio at 16000 Hz")
        if self.closed:
            raise ValueError("Voice microphone stream has closed")
        if not self.listening or self.segmenter is None:
            raise _RetryableVoiceInputError("Voice microphone stream is not ready")
        if self.pending_audio_bytes + len(pcm) > MAX_PENDING_AUDIO_BYTES:
            raise _RetryableVoiceInputError("Voice microphone backlog is full")
        self.pending_audio_bytes += len(pcm)
        try:
            async with self.audio_lock:
                if self.closed:
                    raise ValueError("Voice microphone stream has closed")
                if sequence < self.sequence:
                    raise ValueError("Out-of-order voice microphone audio")
                if sequence > self.sequence:
                    # An earlier pipelined chunk may have been rejected before processing.
                    raise _RetryableVoiceInputError("Out-of-order voice microphone audio")
                # A 200 ms chunk can finish at most one utterance. Check before mutating VAD state.
                self.require_transcription_capacity()
                utterances = await asyncio.to_thread(self.segmenter.feed, pcm)
                if self.closed:
                    raise ValueError("Voice microphone stream has closed")
                self.enqueue(utterances)
                self.sequence += 1
        finally:
            self.pending_audio_bytes -= len(pcm)

    @property
    def pending_utterances(self) -> int:
        # Include running ASR, out-of-order results, and the publishing batch.
        return self.utterance - self.next_utterance + 1

    def require_transcription_capacity(self) -> None:
        if self.pending_utterances >= MAX_PENDING_UTTERANCES:
            raise _RetryableVoiceInputError("Voice transcription backlog is full")

    def enqueue(self, utterances: list[bytes]) -> None:
        if self.pending_utterances + len(utterances) > MAX_PENDING_UTTERANCES:
            raise ValueError("Voice transcription backlog is full")
        for pcm in utterances:
            utterance_id = self.utterance + 1
            self.queue.put_nowait((utterance_id, pcm))
            self.utterance = utterance_id

    async def listening_control(self, listening):
        if self.closed:
            raise ValueError("Voice microphone stream has closed")
        if self.segmenter is None or self.pending_audio_bytes or self.audio_lock.locked():
            raise _RetryableVoiceInputError("Voice microphone stream is not ready")
        async with self.audio_lock:
            self.require_transcription_capacity()
            self.listening = False
            pcm = await asyncio.to_thread(self.segmenter.flush)
            if self.closed:
                raise ValueError("Voice microphone stream has closed")
            if pcm:
                self.enqueue([pcm])
            self.listening = listening

    async def transcribe(self):
        while not self.closed:
            utterance_id, pcm = await self.queue.get()
            try:
                await self.emit("voice.input.transcribing", utterance_id=utterance_id)
                async with asyncio.timeout(ASR_TIMEOUT_SECONDS):
                    result: tuple[str, str | None] = (await transcribe_utterance(pcm), None)
            except asyncio.CancelledError:
                self.queue.task_done()
                raise
            except task_asr.TaskAsrError as exc:
                result = ("", exc.code)
            except Exception:  # noqa: BLE001 - report unexpected ASR failures per utterance
                result = ("", "transcriptionFailed")
            if self.closed:
                self.queue.task_done()
                continue
            self.results[utterance_id] = result
            self.results_ready.set()
            # The publisher owns task_done from here, including buffered results.

    async def publish_results(self):
        deadline = None
        loop = asyncio.get_running_loop()
        while not self.closed:
            self.results_ready.clear()
            batch = []
            for utterance_id in range(self.next_utterance, self.next_utterance + BATCH_SIZE):
                if utterance_id not in self.results:
                    break
                batch.append((utterance_id, self.results[utterance_id]))
            if batch:
                if deadline is None:
                    deadline = loop.time() + BATCH_WAIT_SECONDS
                if len(batch) == BATCH_SIZE or loop.time() >= deadline:
                    try:
                        await self.deliver_results(batch)
                    except Exception:
                        logger.exception("Voice transcript batch delivery failed")
                        try:
                            await self.emit("voice.input.error", utterance_id=batch[-1][0], code="transcriptionFailed")
                        except Exception:
                            logger.exception("Failed to deliver voice input error event")
                    finally:
                        for utterance_id, _ in batch:
                            self.results.pop(utterance_id)
                            self.queue.task_done()
                        self.next_utterance = batch[-1][0] + 1
                    deadline = None
                    continue
            try:
                # Keep the first deadline: later arrivals must not postpone a batch.
                async with asyncio.timeout(None if deadline is None else max(0, deadline - loop.time())):
                    await self.results_ready.wait()
            except TimeoutError:
                pass

    async def deliver_results(self, batch):
        group = []
        for utterance_id, (text, error_code) in batch:
            if error_code is not None:
                # Emit failures in order, flushing earlier text before their IDs.
                await self.deliver_transcript(group)
                group = []
                await self.emit("voice.input.error", utterance_id=utterance_id, code=error_code)
            else:
                group.append((utterance_id, text))
        await self.deliver_transcript(group)

    async def deliver_transcript(self, group):
        if not group or self.closed:
            return
        utterance_id = group[-1][0]
        text = " ".join(text for _, text in group if text)
        await self.emit("voice.input.transcript", utterance_id=utterance_id, transcript=text)

    def revoke(self):
        if self.closed:
            return
        self.closed = True
        for task in (*self.workers, self.publisher, self.initializing):
            if task is not None:
                task.cancel()

    async def close(self):
        self.revoke()
        tasks = [task for task in (*self.workers, self.publisher, self.initializing) if task is not None]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        while not self.queue.empty():
            self.queue.get_nowait()
            self.queue.task_done()
        for _ in self.results:
            self.queue.task_done()
        self.results.clear()


async def start_voice_input(channel, ws, req_id, params, session_id, user_id=None):
    from agent_gateway.common.protocol_ids import is_valid_session_id

    stream = None
    try:
        params = params if isinstance(params, dict) else {}
        target = str(params.get("session_id") or session_id or "")
        startup_id = params.get("startup_id")
        if not is_valid_session_id(target) or target == "new":
            raise ValueError("Voice input requires an existing chat")
        if not isinstance(startup_id, str) or not 0 < len(startup_id) <= 128:
            raise ValueError("Voice input startup identity is required")
        previous = getattr(ws, "_voice_input_stream", None)
        if previous is not None and not previous.closed:
            if (previous.session_id, previous.startup_id) != (target, startup_id):
                raise ValueError("Another voice stream is active on this connection")
            stream = previous
        else:
            if not _has_asr_configuration():
                await channel.send_response(
                    ws, req_id, ok=False, error=_ASR_CONFIG_ERROR, code=_ASR_NOT_CONFIGURED,
                    payload={"detail_key": _ASR_CONFIG_DETAIL_KEY},
                )
                return
            stream = VoiceInputStream(channel, ws, target, startup_id)
            setattr(ws, "_voice_input_stream", stream)  # noqa: B010 - connection-scoped voice stream state
        await stream.start()
        if stream.closed:
            raise ValueError("Voice input startup was cancelled")
        await channel.send_response(ws, req_id, ok=True, payload={"ready": True, "stream_id": stream.id})
    except asyncio.CancelledError:
        if stream is not None:
            await stream.close()
        task = asyncio.current_task()
        if task is not None and task.cancelling():
            raise
        # An explicit stop cancels initialization while the start RPC is still active.
        await channel.send_response(ws, req_id, ok=False, error="Voice input startup cancelled", code="CANCELLED")
    except Exception as exc:  # noqa: BLE001 - convert any failure into a VOICE_INPUT_FAILED response
        if stream is not None:
            await stream.close()
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="VOICE_INPUT_FAILED")


async def control_voice_input(channel, ws, req_id, params, session_id, user_id=None, *, operation):
    stream = None
    try:
        params = params if isinstance(params, dict) else {}
        candidate = getattr(ws, "_voice_input_stream", None)
        if candidate is None and operation == "stop":
            await channel.send_response(ws, req_id, ok=True, payload={"accepted": True})
            return
        target = str(params.get("session_id") or session_id or "")
        if candidate is None or candidate.session_id != target or params.get("startup_id") != candidate.startup_id:
            raise ValueError("Unknown or stale voice stream")
        if operation != "stop" and (candidate.closed or params.get("stream_id") != candidate.id):
            raise ValueError("Unknown or stale voice stream")
        stream = candidate
        if operation == "append":
            await stream.append(params)
        elif operation == "stop":
            await stream.close()
        else:
            await stream.listening_control(operation == "resume")
        await channel.send_response(ws, req_id, ok=True, payload={"accepted": True})
    except _RetryableVoiceInputError as exc:
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code=_VOICE_INPUT_RETRY)
    except asyncio.CancelledError:
        if stream is not None:
            await stream.close()
        raise
    except Exception as exc:  # noqa: BLE001 - convert any failure into a VOICE_INPUT_FAILED response
        if stream is not None:
            await stream.close()
        await channel.send_response(ws, req_id, ok=False, error=str(exc), code="VOICE_INPUT_FAILED")


async def close_voice_input(ws, _sessions=None):
    stream = getattr(ws, "_voice_input_stream", None)
    if stream is not None:
        await stream.close()
