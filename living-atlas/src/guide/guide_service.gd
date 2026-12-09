class_name GuideService
extends Node

## Talks to one provider at a time, streams text, and never switches provider on
## its own. The service cannot navigate, write content or run tools: the only
## things it does are list models and send a prompt.

signal models_ready(models: Array)
signal models_failed(message: String)
signal stream_started()
signal token(text: String)
signal stream_finished(result: Dictionary)
signal stream_failed(message: String)
signal stream_cancelled()

const STATE_IDLE := "idle"
const STATE_CONNECTING := "connecting"
const STATE_STREAMING := "streaming"

var provider_id := GuideProviders.LM_STUDIO
var base_url := ""
var model := ""
var level := "general"
var request_timeout := 45.0

var _api_key := ""
var _client: HTTPClient
var _request: HTTPRequest = null
var _state := STATE_IDLE
var _request_sent := false
var _buffer := ""
var _text := ""
var _allowed: Array = []
var _idle_time := 0.0
var _format := "sse"
var _finished := false


func set_api_key(key: String) -> void:
	# Kept in memory for this session only.
	_api_key = key


func has_key() -> bool:
	if not GuideProviders.needs_key(provider_id):
		return true
	return not effective_key().is_empty()


func effective_key() -> String:
	if not _api_key.strip_edges().is_empty():
		return _api_key.strip_edges()
	return GuideProviders.key_from_environment(provider_id)


func is_streaming() -> bool:
	return _state != STATE_IDLE


func describe() -> Dictionary:
	var info := GuideProviders.describe(provider_id)
	return {
		"provider": provider_id,
		"name": str(info.get("name", provider_id)),
		"base_url": base_url if not base_url.strip_edges().is_empty() else str(info.get("base", "")),
		"model": model,
		"needs_key": GuideProviders.needs_key(provider_id),
		"has_key": has_key(),
		"note": str(info.get("note", "")),
	}


func list_models() -> void:
	if _request != null and is_instance_valid(_request):
		_request.cancel_request()
		_request.queue_free()
		_request = null
	var request := HTTPRequest.new()
	request.timeout = 8.0
	add_child(request)
	_request = request
	request.request_completed.connect(_on_models_completed)
	var url := GuideProviders.models_url(provider_id, base_url)
	var headers := GuideProviders.headers(provider_id, effective_key(), false)
	var error := request.request(url, headers, HTTPClient.METHOD_GET)
	if error != OK:
		models_failed.emit("could not start the model request (%s)" % error_string(error))


func _on_models_completed(result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	if _request != null and is_instance_valid(_request):
		_request.queue_free()
		_request = null
	if result != HTTPRequest.RESULT_SUCCESS:
		models_failed.emit("no answer from %s (%s)" % [str(describe().get("base_url", "")), _result_text(result)])
		return
	if response_code != 200:
		models_failed.emit("model list returned HTTP %d" % response_code)
		return
	var models := GuideProviders.parse_models(provider_id, body.get_string_from_utf8())
	if models.is_empty():
		models_failed.emit("the server answered but listed no models")
		return
	models_ready.emit(models)


func _result_text(result: int) -> String:
	match result:
		HTTPRequest.RESULT_CANT_CONNECT:
			return "connection refused"
		HTTPRequest.RESULT_CANT_RESOLVE:
			return "host not found"
		HTTPRequest.RESULT_CONNECTION_ERROR:
			return "connection error"
		HTTPRequest.RESULT_TLS_HANDSHAKE_ERROR:
			return "TLS handshake failed"
		HTTPRequest.RESULT_TIMEOUT:
			return "timeout"
	return "error %d" % result


## Starts a streamed answer. Citations are validated by the caller when the
## stream finishes, because a tag can be split across two chunks.
func start(messages: Array, allowed_source_ids: Array) -> void:
	if _state != STATE_IDLE:
		stream_failed.emit("a request is already running")
		return
	var url := GuideProviders.chat_url(provider_id, base_url)
	if model.strip_edges().is_empty():
		stream_failed.emit("choose a model first")
		return
	if GuideProviders.needs_key(provider_id) and effective_key().is_empty():
		stream_failed.emit("this provider needs an API key; set %s or paste a key" % str(GuideProviders.describe(provider_id).get("key_env", "the key")))
		return

	_allowed = allowed_source_ids.duplicate()
	_text = ""
	_buffer = ""
	_finished = false
	_request_sent = false
	_idle_time = 0.0
	_format = GuideProviders.stream_format(provider_id)

	var parts := _split_url(url)
	if parts.is_empty():
		stream_failed.emit("bad endpoint URL: %s" % url)
		return
	_client = HTTPClient.new()
	var tls: TLSOptions = null
	if bool(parts["tls"]):
		tls = TLSOptions.client()
	var connect_error := _client.connect_to_host(str(parts["host"]), int(parts["port"]), tls)
	if connect_error != OK:
		_client = null
		stream_failed.emit("could not connect to %s:%d (%s)" % [parts["host"], parts["port"], error_string(connect_error)])
		return
	_client.set_read_chunk_size(2048)
	_pending_path = str(parts["path"])
	_state = STATE_CONNECTING
	stream_started.emit()


var _pending_path := ""


## Splits a URL into host, port, path and whether TLS is needed.
func _split_url(url: String) -> Dictionary:
	var rest := url.strip_edges()
	var tls := false
	if rest.begins_with("https://"):
		tls = true
		rest = rest.substr(8)
	elif rest.begins_with("http://"):
		rest = rest.substr(7)
	elif not rest.begins_with("https://"):
		return {}
	var slash := rest.find("/")
	var host_port := rest if slash < 0 else rest.substr(0, slash)
	var path := "/" if slash < 0 else rest.substr(slash)
	if host_port.is_empty():
		return {}
	var host := host_port
	var port := 443 if tls else 80
	var colon := host_port.rfind(":")
	if colon > 0:
		host = host_port.substr(0, colon)
		port = int(host_port.substr(colon + 1))
	if host.is_empty() or port <= 0:
		return {}
	return {"host": host, "port": port, "path": path, "tls": tls}


func cancel() -> void:
	if _state == STATE_IDLE:
		return
	if _client != null:
		_client.close()
		_client = null
	_state = STATE_IDLE
	stream_cancelled.emit()


func _process(delta: float) -> void:
	if _state == STATE_IDLE or _client == null:
		return
	_idle_time += delta
	if _idle_time > request_timeout:
		_fail("the provider did not answer within %d seconds" % int(request_timeout))
		return
	var status := _client.poll()
	match status:
		HTTPClient.STATUS_CONNECTING, HTTPClient.STATUS_RESOLVING:
			pass
		HTTPClient.STATUS_CONNECTED:
			if not _request_sent:
				_send_chat_request()
		HTTPClient.STATUS_REQUESTING:
			pass
		HTTPClient.STATUS_BODY:
			_read_body()
		HTTPClient.STATUS_DISCONNECTED:
			_finish()
		HTTPClient.STATUS_CANT_CONNECT:
			_fail("connection refused by %s" % str(describe().get("base_url", "")))
		HTTPClient.STATUS_CANT_RESOLVE:
			_fail("host not found")
		HTTPClient.STATUS_CONNECTION_ERROR:
			_fail("connection dropped")
		HTTPClient.STATUS_TLS_HANDSHAKE_ERROR:
			_fail("TLS handshake failed")


func _send_chat_request() -> void:
	_request_sent = true
	_state = STATE_STREAMING
	var body := GuideProviders.chat_body(provider_id, model, _messages, true)
	var headers := GuideProviders.headers(provider_id, effective_key(), true)
	var error := _client.request(HTTPClient.METHOD_POST, _pending_path, headers, JSON.stringify(body))
	if error != OK:
		_fail("could not send the request (%s)" % error_string(error))


var _messages: Array = []


func _read_body() -> void:
	if _client == null:
		return
	if _client.get_status() == HTTPClient.STATUS_BODY and not _client.has_response():
		return
	var code := _client.get_response_code()
	if code != 200 and _text.is_empty():
		_fail("provider returned HTTP %d" % code)
		return
	var chunk := _client.read_response_body_chunk()
	_idle_time = 0.0
	if chunk.size() > 0:
		_buffer += chunk.get_string_from_utf8()
		_drain_lines()
	if _client.get_status() == HTTPClient.STATUS_CONNECTED:
		# The server kept the socket open but the body is complete.
		_finish()


func _drain_lines() -> void:
	var split := StreamParser.take_lines(_buffer)
	_buffer = str(split["rest"])
	for line in split["lines"]:
		var parsed := StreamParser.parse_line(str(line), _format)
		if parsed.has("error"):
			_fail(str(parsed["error"]))
			return
		var text := str(parsed.get("text", ""))
		if not text.is_empty():
			_text += text
			token.emit(text)
		if bool(parsed.get("done", false)):
			_finish()
			return


func _finish() -> void:
	if _state == STATE_IDLE or _finished:
		return
	_finished = true
	if _client != null:
		_client.close()
		_client = null
	_state = STATE_IDLE
	var result := {
		"text": _text,
		"provider": provider_id,
		"model": model,
		"cancelled": false,
	}
	stream_finished.emit(result)


func _fail(message: String) -> void:
	if _client != null:
		_client.close()
		_client = null
	_state = STATE_IDLE
	_finished = true
	stream_failed.emit(message)


## Starts a stream with an explicit message list. Kept separate so the caller
## decides what the model sees.
func start_with(messages: Array, allowed_source_ids: Array) -> void:
	_messages = messages
	start(messages, allowed_source_ids)
