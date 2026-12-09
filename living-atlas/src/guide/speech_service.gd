class_name SpeechService
extends Node

## Narration with three local-first back ends and an honest fallback.
##
##   1. HTTP: an OpenAI-compatible /v1/audio/speech endpoint (LM Studio, Kokoro,
##      Piper's HTTP server, or any compatible local server). No key is needed
##      for a loopback server; a key is sent only if one is configured.
##   2. Piper: the piper binary and an .onnx model, run as a local process.
##   3. The operating system voice (DisplayServer TTS).
##   Off: no audio at all.
##
## Sentences are queued as they stream in, so speech starts on the first
## sentence. Captions are always on screen in the panel, so the tour and the
## guide still work with the sound off or with no voice installed.

signal state_changed(text: String)
signal sentence_started(index: int)
signal failed(message: String)

enum Mode { AUTO, HTTP, PIPER, OS, OFF }

const MODE_IDS := ["auto", "http", "piper", "os", "off"]

var mode := Mode.AUTO
var http_url := ""
var http_voice := "af_heart"
var http_model := "tts-1"
var http_api_key := ""
var piper_binary := ""
var piper_model := ""

var _queue: Array = []
var _index := 0
var _player: AudioStreamPlayer
var _request: HTTPRequest
var _speaking := false
var _busy_http := false
var _current_file := ""
var _piper_thread: Thread
const TEMP_DIR := "user://tts"
const TEMP_MAX_AGE_SECONDS := 86400


func _ready() -> void:
	_player = AudioStreamPlayer.new()
	_player.name = "SpeechPlayer"
	_player.finished.connect(_on_player_finished)
	add_child(_player)
	DirAccess.make_dir_recursive_absolute(TEMP_DIR)
	_prune_temp_files()


## Synthesized audio is temporary. Delete files left by an earlier session so
## the data directory cannot grow without bound.
func _prune_temp_files() -> void:
	var dir := DirAccess.open(TEMP_DIR)
	if dir == null:
		return
	var now := Time.get_unix_time_from_system()
	for name in dir.get_files():
		var path := TEMP_DIR.path_join(name)
		var modified := FileAccess.get_modified_time(path)
		if modified > 0 and now - float(modified) > float(TEMP_MAX_AGE_SECONDS):
			DirAccess.remove_absolute(ProjectSettings.globalize_path(path))


## Which back end will actually speak right now. Stated in the panel, so the
## learner never has to guess whether a server is being used.
func resolved_provider() -> String:
	match mode:
		Mode.OFF:
			return "off"
		Mode.HTTP:
			return "http" if not http_url.strip_edges().is_empty() else "os"
		Mode.PIPER:
			return "piper" if _piper_ready() else "os"
		Mode.OS:
			return "os"
	# Auto: the best local option that is configured, then the OS voice.
	if not http_url.strip_edges().is_empty():
		return "http"
	if _piper_ready():
		return "piper"
	return "os"


func available() -> bool:
	var provider := resolved_provider()
	if provider == "off":
		return false
	if provider == "os":
		return Speech.available()
	return true


func describe() -> String:
	match resolved_provider():
		"http":
			return "Neural voice over HTTP at %s" % http_url
		"piper":
			return "Piper voice at %s" % piper_model
		"os":
			return "System voice" if Speech.available() else "No voice available; captions only"
		"off":
			return "Narration off"
	return "Unknown"


func is_speaking() -> bool:
	return _speaking or not _queue.is_empty()


## Speaks one block of text, replacing anything still queued.
func speak(text: String) -> bool:
	if text.strip_edges().is_empty():
		return false
	stop()
	_queue = [text]
	_index = 0
	return _speak_next()


## Adds streamed sentences to the queue without cutting off the current one.
func queue_sentences(sentences: Array) -> void:
	for sentence in sentences:
		var text := str(sentence).strip_edges()
		if not text.is_empty():
			_queue.append(text)
	if not _speaking:
		_speak_next()


func stop() -> void:
	_queue.clear()
	_index = 0
	_speaking = false
	_busy_http = false
	if _piper_thread != null and _piper_thread.is_started():
		_piper_thread.wait_to_finish()
	_piper_thread = null
	if _player != null:
		_player.stop()
	if _request != null and is_instance_valid(_request):
		_request.cancel_request()
	Speech.stop(Speech.UTTERANCE_TOUR)


func pending() -> int:
	return _queue.size()


func _speak_next() -> bool:
	if _speaking:
		return true
	if _queue.is_empty():
		_speaking = false
		return false
	var text := str(_queue.pop_front())
	_index += 1
	sentence_started.emit(_index)
	match resolved_provider():
		"off":
			_speaking = false
			return false
		"http":
			return _speak_http(text)
		"piper":
			if _speak_piper(text):
				return true
			return _speak_os(text)
		_:
			return _speak_os(text)


func _speak_os(text: String) -> bool:
	if not Speech.available():
		# No system voice. The caption is already on screen; say so once.
		_speaking = false
		state_changed.emit("No voice installed. Captions are shown instead.")
		return false
	_speaking = true
	Speech.speak(text, Speech.UTTERANCE_TOUR, 1.0)
	# DisplayServer gives no completion callback, so estimate from length and
	# keep the captions as the real source of timing.
	var seconds := clampf(float(text.length()) / 14.0, 1.2, 12.0)
	get_tree().create_timer(seconds).timeout.connect(_on_player_finished)
	return true


func _speak_http(text: String) -> bool:
	if _request != null and is_instance_valid(_request):
		_request.queue_free()
		_request = null
	var request := HTTPRequest.new()
	request.timeout = 30.0
	add_child(request)
	_request = request
	request.request_completed.connect(_on_http_completed)
	var headers := PackedStringArray(["Content-Type: application/json"])
	if not http_api_key.strip_edges().is_empty():
		headers.append("Authorization: Bearer " + http_api_key.strip_edges())
	var body := {
		"model": http_model,
		"input": text,
		"voice": http_voice,
		"response_format": "wav",
	}
	var error := request.request(http_url, headers, HTTPClient.METHOD_POST, JSON.stringify(body))
	if error != OK:
		request.queue_free()
		_request = null
		failed.emit("could not start the speech request (%s)" % error_string(error))
		return _speak_os(text)
	_speaking = true
	_busy_http = true
	return true


func _on_http_completed(result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	_busy_http = false
	if _request != null and is_instance_valid(_request):
		_request.queue_free()
		_request = null
	if result != HTTPRequest.RESULT_SUCCESS or response_code != 200 or body.is_empty():
		failed.emit("the speech server did not return audio (HTTP %d); using the system voice" % response_code)
		_speaking = false
		_speak_next()
		return
	var path := TEMP_DIR.path_join("speech_%d.wav" % Time.get_ticks_msec())
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		failed.emit("could not write the audio file")
		_speaking = false
		_speak_next()
		return
	file.store_buffer(body)
	file.close()
	if not _play_file(path):
		failed.emit("the audio file could not be decoded")
		_speaking = false
		_speak_next()


func _play_file(path: String) -> bool:
	var stream := AudioStreamWAV.load_from_file(path, {})
	if stream == null:
		return false
	_current_file = path
	_player.stream = stream
	_player.play()
	_speaking = true
	return true


## Piper is a separate process and can take seconds, so it runs on a thread.
## The window keeps drawing while it synthesizes.
func _speak_piper(text: String) -> bool:
	if not _piper_ready():
		return false
	var text_path := TEMP_DIR.path_join("piper_input_%d.txt" % Time.get_ticks_msec())
	var out_path := TEMP_DIR.path_join("piper_out_%d.wav" % Time.get_ticks_msec())
	var file := FileAccess.open(text_path, FileAccess.WRITE)
	if file == null:
		return false
	file.store_string(text)
	file.close()
	var command := "cat %s | %s --model %s --output_file %s" % [
		_shell_quote(ProjectSettings.globalize_path(text_path)),
		_shell_quote(piper_binary),
		_shell_quote(piper_model),
		_shell_quote(ProjectSettings.globalize_path(out_path)),
	]
	_piper_thread = Thread.new()
	var started := _piper_thread.start(_run_piper.bind(command, out_path, text_path))
	if started != OK:
		_piper_thread = null
		return false
	_speaking = true
	return true


func _run_piper(command: String, out_path: String, text_path: String) -> void:
	var output: Array = []
	var code := OS.execute("/bin/sh", ["-c", command], output, true)
	_on_piper_done.call_deferred(code, out_path, text_path)


func _on_piper_done(code: int, out_path: String, text_path: String) -> void:
	if _piper_thread != null and _piper_thread.is_started():
		_piper_thread.wait_to_finish()
	_piper_thread = null
	DirAccess.remove_absolute(ProjectSettings.globalize_path(text_path))
	if not _speaking:
		# Stopped while piper was running: drop the audio.
		DirAccess.remove_absolute(ProjectSettings.globalize_path(out_path))
		return
	if code != 0:
		failed.emit("piper exited with code %d; using the system voice" % code)
		_speaking = false
		_speak_next()
		return
	if not _play_file(out_path):
		failed.emit("the piper audio could not be decoded")
		_speaking = false
		_speak_next()


func _piper_ready() -> bool:
	return not piper_binary.strip_edges().is_empty() and not piper_model.strip_edges().is_empty() \
		and FileAccess.file_exists(piper_model)


func _shell_quote(value: String) -> String:
	return "'" + value.replace("'", "'\\''") + "'"


func _on_player_finished() -> void:
	_speaking = false
	if not _current_file.is_empty():
		DirAccess.remove_absolute(ProjectSettings.globalize_path(_current_file))
		_current_file = ""
	if _queue.is_empty():
		return
	_speak_next()


func mode_id() -> String:
	return MODE_IDS[clampi(int(mode), 0, MODE_IDS.size() - 1)]


func set_mode_id(id: String) -> void:
	var index := MODE_IDS.find(id)
	mode = index if index >= 0 else Mode.AUTO
