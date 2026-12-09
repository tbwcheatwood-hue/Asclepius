class_name Speech
extends RefCounted

## System speech through DisplayServer (speech-dispatcher on Linux, SAPI on
## Windows, NSSpeechSynthesizer on macOS). The text is always captioned as well,
## so narration works when no voice is installed.

const UTTERANCE_TOUR := 1
const UTTERANCE_GUIDE := 2


static func available() -> bool:
	return not DisplayServer.tts_get_voices().is_empty()


static func voice_names() -> Array:
	var names: Array = []
	for voice in DisplayServer.tts_get_voices():
		names.append(str(voice.get("name", voice.get("id", "voice"))))
	return names


static func speak(text: String, utterance := UTTERANCE_TOUR, rate := 1.0) -> bool:
	if text.strip_edges().is_empty() or not available():
		return false
	DisplayServer.tts_speak(text, "", 60, rate, 1.0, utterance, false)
	return true


static func stop(utterance := UTTERANCE_TOUR) -> void:
	if available():
		DisplayServer.tts_stop()
