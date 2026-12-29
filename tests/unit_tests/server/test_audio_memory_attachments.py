"""Audio memory selectors are derived only from this session's persisted files."""
from pathlib import Path
import pytest
from jiuwenswarm.server.runtime.attachments import video_attachments as media

@pytest.mark.parametrize("language", ["zh", "en"])
def test_audio_selectors_are_scoped_and_replace_untrusted_hints(tmp_path, monkeypatch, language):
    monkeypatch.setattr(media, "get_agent_sessions_dir", lambda: tmp_path)
    uploads = tmp_path / "audio-session" / "uploads"
    uploads.mkdir(parents=True)
    audio = uploads / "meeting.wav"
    audio.write_bytes(b"audio")
    foreign = tmp_path / "private.wav"
    foreign.write_bytes(b"private")
    files = {"audio_memory_attachments": {"uri": foreign.as_uri()},
             "uploaded_documents": [{"path": str(audio)}, {"path": str(foreign)}]}
    result = media.video_upload_prompt_files(files, "audio-session", language=language)
    assert result["audio_memory_attachments"]["audios"] == [
        {"filename": audio.name, "uri": audio.as_uri()}]
    assert "agent_memory_audio_submit" in result["audio_memory_attachments"]["usage"]
    assert media.audio_upload_prompt_files(files, "other-session").get("audio_memory_attachments") is None

def test_audio_selector_rejects_hardlinks(tmp_path, monkeypatch):
    monkeypatch.setattr(media, "get_agent_sessions_dir", lambda: tmp_path)
    root = tmp_path / "audio-session" / "uploads"
    root.mkdir(parents=True)
    original = tmp_path / "private.wav"
    original.write_bytes(b"private")
    link = root / "audio.wav"
    link.hardlink_to(original)
    files = {"uploaded_documents": [{"path": str(link)}]}
    assert "audio_memory_attachments" not in media.audio_upload_prompt_files(files, "audio-session")
