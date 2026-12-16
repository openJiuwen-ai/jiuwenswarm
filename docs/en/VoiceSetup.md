# Voice setup

## Speech synthesis

Open **Settings → Experimental → Speech synthesis**. Select CosyVoice2 for an HTTP(S) speech endpoint or Qwen Omni for a Realtime WebSocket endpoint. Save the endpoint, API key, model, and default voice. **Test TTS** sends a short sample to the saved provider and plays the returned audio. Speech transcription continues to use its own settings.

## Microphone streaming

Microphone streaming requires the speech transcription service URL and model in **Settings → Voice**. In the chat composer, select **Start voice streaming** and allow microphone access. Completed utterances are sent as chat input. Pause finishes the current utterance. Stop or switch conversations to end the stream.

**Settings → Experimental → Microphone streaming** controls the confidence and frame count used to detect the start of speech. Restart voice streaming after changing those values.
