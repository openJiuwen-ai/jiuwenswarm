"""Short-lived CPU whisper.cpp worker, dispatched as a bundled Python script."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import wave


def main() -> None:
    """Load only a prepared local model and write a bounded result file."""
    plan = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    native = str(Path(plan["native"]).resolve())
    # The verified runtime must take precedence over ambient installations.
    sys.path = [native, *sys.path]
    dll_directory = os.add_dll_directory(native) if os.name == "nt" else None
    # Native inference and its optional imports stay outside the Host process.
    import numpy as np
    from pywhispercpp.model import Model

    model_path = Path(plan["model"])
    if not model_path.is_file():
        raise ValueError("transcription_not_ready")
    model = Model(
        str(model_path), context_params={"use_gpu": False},
        n_threads=min(4, max(1, (os.cpu_count() or 2) // 2)),
        language="zh", no_context=True, print_realtime=False,
        print_progress=False, print_timestamps=False, suppress_non_speech_tokens=True,
    )
    text = ""
    if plan.get("audio"):
        with wave.open(plan["audio"], "rb") as stream:
            if (stream.getnchannels(), stream.getsampwidth(), stream.getframerate()) != (1, 2, 16000):
                raise ValueError("invalid_audio_segment")
            frames = stream.readframes(31 * 16000 + 1)
        if len(frames) > 31 * 16000 * 2:
            raise ValueError("invalid_audio_segment")
        samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768.0
        # Whisper can hallucinate sentences on digital silence.
        if samples.size and float(np.max(np.abs(samples))) > 0.001:
            text = "".join(segment.text for segment in model.transcribe(samples)).strip()[:50_000]
    Path(plan["output"]).write_text(json.dumps({"text": text}, ensure_ascii=False), encoding="utf-8")
    if dll_directory is not None:
        dll_directory.close()


if __name__ == "__main__":
    main()
