"""Native Gemini TTS and STT using the google-genai SDK.

Uses ``GOOGLE_API_KEY`` (or ``GEMINI_API_KEY``) directly — no Google Cloud
service-account JSON file (``GOOGLE_APPLICATION_CREDENTIALS``) is required.
Compatible with any LLM provider (Ollama, OpenAI, or Gemini).
"""
import io
import logging
import os
import re
import wave

from google import genai
from google.genai import types

import memory

_logger = logging.getLogger(__name__)
_client = None

# Gemini native TTS prebuilt voices (work across languages automatically).
VALID_VOICES = {
    "Aoede", "Charon", "Fenrir", "Kore", "Leda", "Orus", "Puck", "Zephyr",
}

# Friendly mapping in case the user switches from Kokoro to Gemini while their
# DB profile still holds a Kokoro voice id (e.g. "af_kore", "am_puck").
_KOKORO_TO_GEMINI_VOICE = {
    "af_aoede": "Aoede",
    "af_kore": "Kore",
    "af_heart": "Zephyr",
    "af_bella": "Leda",
    "af_sky": "Aoede",
    "am_puck": "Puck",
    "am_fenrir": "Fenrir",
    "am_michael": "Charon",
    "bf_emma": "Leda",
    "bm_george": "Orus",
    "bm_fable": "Charon",
    "ef_dora": "Aoede",
    "em_alex": "Orus",
    "em_santa": "Charon",
}

_EXT_TO_MIME = {
    ".webm": "audio/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mp3",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
}


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError(
                "GOOGLE_API_KEY (or GEMINI_API_KEY) must be set to use Gemini native audio."
            )
        _client = genai.Client(api_key=api_key)
    return _client


def _resolve_voice(voice_name: str) -> str:
    if not voice_name:
        return "Kore"
    if voice_name in VALID_VOICES:
        return voice_name
    mapped = _KOKORO_TO_GEMINI_VOICE.get(voice_name.lower())
    if mapped:
        return mapped
    # Handle capitalized match (e.g. "kore" -> "Kore")
    cap = voice_name.strip().capitalize()
    if cap in VALID_VOICES:
        return cap
    return "Kore"


def getTextFromAudio(audioData: memory.AudioData, file_path: str) -> str:
    """Transcribe an audio file using Gemini's native audio understanding."""
    client = _get_client()
    stt_model = os.getenv("GEMINI_STT_MODEL") or "gemini-2.5-flash"

    with open(file_path, "rb") as f:
        audio_bytes = f.read()

    ext = os.path.splitext(file_path)[1].lower()
    mime_type = _EXT_TO_MIME.get(ext, "audio/webm")

    lang_hint = f" The speaker is likely speaking {audioData.language}." if getattr(audioData, "language", None) else ""
    prompt = (
        "Transcribe the spoken audio verbatim with proper punctuation."
        f"{lang_hint} Return ONLY the transcription text, nothing else. "
        "If there is no speech, return an empty string."
    )

    response = client.models.generate_content(
        model=stt_model,
        contents=[
            prompt,
            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
        ],
    )
    return (response.text or "").strip()


def getAudioFromText(audioData: memory.AudioData, text: str, uuid: str, voice_name: str = "") -> str:
    """Synthesize speech using Gemini's native TTS and write a 24kHz WAV file."""
    client = _get_client()
    tts_model = os.getenv("GEMINI_TTS_MODEL") or "gemini-2.5-flash-preview-tts"
    voice = _resolve_voice(voice_name or getattr(audioData, "voice_name", ""))

    response = client.models.generate_content(
        model=tts_model,
        contents=text,
        config=types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name=voice,
                    )
                )
            ),
        ),
    )

    audio_parts = []
    if response.candidates:
        content = response.candidates[0].content
        if content and content.parts:
            for part in content.parts:
                inline = getattr(part, "inline_data", None)
                if inline and inline.data:
                    audio_parts.append((inline.data, getattr(inline, "mime_type", "") or ""))

    if not audio_parts:
        raise RuntimeError(
            f"Gemini TTS ({tts_model}) returned no audio data for voice '{voice}'."
        )

    wav_file = f"audio/{uuid}-tts.wav"

    # Unary Gemini TTS responses often return a complete WAV container (RIFF
    # header + audio frames + trailing metadata chunks). Wrapping an already-
    # containerized WAV inside another wave.open() causes the trailing metadata
    # to be played back as 1-2s of white noise / static at the end.
    first_data, first_mime = audio_parts[0]
    if first_data.startswith(b"RIFF") or "wav" in first_mime.lower():
        if len(audio_parts) == 1:
            with open(wav_file, "wb") as f:
                f.write(first_data)
        else:
            # Concatenate only the audio frames from each WAV part, stripping
            # headers and trailing metadata chunks.
            frames = []
            params = None
            for data, _ in audio_parts:
                with wave.open(io.BytesIO(data), "rb") as rf:
                    if params is None:
                        params = (rf.getnchannels(), rf.getsampwidth(), rf.getframerate())
                    frames.append(rf.readframes(rf.getnframes()))
            channels, sampwidth, framerate = params
            with wave.open(wav_file, "wb") as wf:
                wf.setnchannels(channels)
                wf.setsampwidth(sampwidth)
                wf.setframerate(framerate)
                wf.writeframes(b"".join(frames))
    else:
        # Raw PCM (e.g. audio/L16;codec=pcm;rate=24000)
        rate_match = re.search(r"rate=(\d+)", first_mime)
        sample_rate = int(rate_match.group(1)) if rate_match else 24000
        pcm_bytes = b"".join(data for data, _ in audio_parts)
        with wave.open(wav_file, "wb") as wf:
            wf.setnchannels(1)            # Mono
            wf.setsampwidth(2)            # 16-bit PCM
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_bytes)

    return wav_file
