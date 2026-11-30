import html 

from robotito_ai import speechToText,textToSpeech
from google.cloud import texttospeech
from google.cloud import speech
import memory

def text_to_ssml(text):
    # Escape special characters to avoid conflicts with SSML commands
    escaped_text = html.escape(text)

    # Wrap the text in the <speak> tag
    ssml = f"<speak>{escaped_text}</speak>"

    return ssml
def getTextFromAudio(audioData:memory.AudioData,file_path):
  with open(file_path, "rb") as audio_file:
    content = audio_file.read()
  audio = speech.RecognitionAudio(content=content)
 
  config = speech.RecognitionConfig(
      encoding=speech.RecognitionConfig.AudioEncoding.WEBM_OPUS,
      sample_rate_hertz=48000,
      language_code=audioData.language,
      enable_automatic_punctuation=True,
  )
  # Perform speech recognition
  response = speechToText.recognize(config= config, audio=audio)

  # Print the transcription results
  text=""
  for result in response.results:
      text=text+ result.alternatives[0].transcript
  return text

_DEFAULT_CLOUD_VOICES = {
    "en-US": "en-US-Neural2-C",
    "en-GB": "en-GB-Neural2-A",
    "es-ES": "es-ES-Neural2-A",
}


def getAudioFromText(audioData:memory.AudioData,text,uuid,voice_name):
  ssml_output = text_to_ssml(text)
    # Set the text input
  synthesis_input = texttospeech.SynthesisInput(ssml=ssml_output)
  lang_code = audioData.language or "en-US"
  if lang_code == "en-EU":
      lang_code = "en-US"
  valid_cloud_voice = False
  if voice_name:
      parts = voice_name.split("-")
      if len(parts) >= 3 and len(parts[0]) == 2 and len(parts[1]) == 2:
          lang_code = f"{parts[0]}-{parts[1]}"
          valid_cloud_voice = True
  if not valid_cloud_voice:
      voice_name = _DEFAULT_CLOUD_VOICES.get(lang_code, "en-US-Neural2-C")
  voice = texttospeech.VoiceSelectionParams(
        language_code=lang_code,
        name=voice_name,
    )
    
    # Set audio configuration
  audio_config = texttospeech.AudioConfig(
        audio_encoding=texttospeech.AudioEncoding.LINEAR16
    )
    
    # Generate speech
  response = textToSpeech.synthesize_speech(
        input=synthesis_input,
        voice=voice,
        audio_config=audio_config
    )
  output_filename = f"audio/output_{uuid}.wav"
  with open(output_filename, "wb") as out:
        out.write(response.audio_content)        
  return output_filename