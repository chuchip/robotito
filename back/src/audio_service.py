"""Audio helpers: speech-to-text and text-to-speech dispatch.

The active STT / TTS backend is selected by calling `init()` from the app
entry point with the provider names and local pipelines.
"""
import logging

import memory


_stt: str = "gemini"
_tts: str = "gemini"
_local_whisper = None
_logger: logging.Logger = logging.getLogger(__name__)
_kokoro_pipelines: dict = {}


def init(stt: str, tts: str, local_whisper=None, logger: logging.Logger = None):
    global _stt, _tts, _local_whisper, _logger
    _stt = stt
    _tts = tts
    _local_whisper = local_whisper
    if logger is not None:
        _logger = logger


def getTextFromAudio(audioData: memory.AudioData, filepath):
    if _stt == "local":
        language_whisper = {
            'en-EU': 'english',
            'en-GB': 'english',
            'es-ES': 'spanish',
        }.get(audioData.language, None)
        return _local_whisper(
            filepath,
            return_timestamps=True,
            generate_kwargs={"language": language_whisper},
        )['text']
    if _stt == "gemini":
        import sound_gemini
        return sound_gemini.getTextFromAudio(audioData, filepath)
    if _stt == "google_cloud":
        import sound_google
        return sound_google.getTextFromAudio(audioData, filepath)
    import sound_openai
    return sound_openai.stt_api_whisper(filepath)


def getAudioFromKokoro(text, audioData, uuid, voice_name: str = ""):
    import soundfile as sf
    import numpy as np
    import os
    if voice_name == "":
        voice_name = audioData.voice_name

    target_lang = audioData.language
    if voice_name and len(voice_name) > 1 and voice_name[0] in ('a', 'b', 'e', 'j', 'z') and voice_name[1] in ('f', 'm'):
        target_lang = voice_name[0]

    global _kokoro_pipelines
    if audioData.kpipeline is not None and not _kokoro_pipelines:
        lang_code = {'en-EU': 'a', 'en-GB': 'b', 'es-ES': 'e'}.get(audioData.language, audioData.language)
        _kokoro_pipelines[lang_code] = audioData.kpipeline

    if target_lang not in _kokoro_pipelines:
        from kokoro import KPipeline
        _kokoro_pipelines[target_lang] = KPipeline(lang_code=target_lang)
    pipeline = _kokoro_pipelines[target_lang]

    # Sanitize text before passing to Kokoro/espeak. Newlines cause espeak to
    # produce more output lines than input lines, triggering a RuntimeError in
    # phonemizer's words_mismatch check.
    import re as _re
    text = _re.sub(r'[\r\n]+', ' ', text)
    text = _re.sub(r'[^\S ]+', ' ', text)
    text = text.strip()

    generator = pipeline(
        text,
        voice=voice_name,
        speed=1,
        split_pattern=r'\n+',
    )

    total = None
    for i, (gs, ps, audio) in enumerate(generator):
        if i == 0:
            total = audio
        else:
            total = np.concatenate((total, audio), axis=0)
    if total is None or np.asarray(total).size == 0:
        raise ValueError("Kokoro produced no audio for the input text")
    wav_file = f"audio/{uuid}-tts.wav"
    sf.write(wav_file, total, 24000)
    return wav_file


def getAudioFromText(text, audioData, uuid, voice_name):
    if _tts == "kokoro":
        return getAudioFromKokoro(text, audioData, uuid, voice_name)
    if _tts == "gemini":
        import sound_gemini
        return sound_gemini.getAudioFromText(audioData, text, uuid, voice_name)
    if _tts == "google_cloud":
        import sound_google
        return sound_google.getAudioFromText(audioData, text, uuid, voice_name)
    import sound_openai
    return sound_openai.getAudioFromText(audioData, text, uuid, voice_name)


def set_language(audioData, languageInput):
    if languageInput != audioData.language:
        audioData.language = languageInput
    if _tts == 'kokoro':
        from kokoro import KPipeline
        try:
            language_kokoro = {
                'en-EU': 'a',
                'en-GB': 'b',
                'es-ES': 'e',
            }.get(languageInput, None)
            if language_kokoro is None:
                language_kokoro = languageInput
            audioData.kpipeline = KPipeline(lang_code=language_kokoro)
        except AssertionError:
            _logger.info("Oppss.. pipeline bad configuration")
