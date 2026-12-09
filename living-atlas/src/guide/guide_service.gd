class_name GuideService
extends Node

## Talks to one provider at a time, streams text, and never switches provider on
## its own. The service cannot navigate, write content or run tools: the only
## things it does are list models and send a prompt.
##
## The request is a snapshot: provider, endpoint, model and key are copied when
## the stream starts, so a settings change cannot redirect or relabel an answer
## that is already running.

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
## A stream is given this long in total, however slowly the tokens arrive.
const RESPONSE_BUDGET := 120.0

var provider_id := GuideProviders.LM_STUDIO
var base_url := ""
var model := ""
var level := "general"
var request_timeout := 45.0

var _api_key := ""
var _client: HTTPClient
var _request: HTTPRequest = null
var _models_request_id := 0
var _state := STATE_IDLE
var _request_sent := false
var _text := ""
var _allowed: Array = []
var _idle_time := 0.0
var _elapsed := 0.0
var _format := "sse"
var _finished := false
var _receive := PackedByteArray()

# The frozen request. Nothing here changes until the next start().
var _req_provider := ""
var _req_model := ""
var _req_key := ""
var _req_path := ""
var _req_format := "sse"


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
	var problem := GuideProviders.endpoint_error(provider_id, base_url)
	if not problem.is_empty():
		models_failed.emit(problem)
		return
	if _request != null and is_instance_valid(_request):
		_request.cancel_request()
		_request.queue_free()
		_request = null
	_models_request_id += 1
	var request := HTTPRequest.new()
	request.timeout = 8.0
	# A redirect can move a bearer token to another host, so refuse them.
	request.max_redirects = 0
	request.set_meta("request_id", _models_request_id)
	add_child(request)
	_request = request
	request.request_completed.connect(_on_models_completed.bind(request))
	var url := GuideProviders.models_url(provider_id, base_url)
	var headers := GuideProviders.headers(provider_id, effective_key(), false)
	var error := request.request(url, headers, HTTPClient.METHOD_GET)
	if error != OK:
		_release_request(request)
		models_failed.emit("could not start the model request (%s)" % error_string(error))


func _release_request(request: HTTPRequest) -> void:
	if request != null and is_instance_valid(request):
		request.queue_free()
	if _request == request:
		_request = null


func _on_models_completed(result: int, response_code: int, _headers: PackedStringArray,
		body: PackedByteArray, request: HTTPRequest) -> void:
	var request_id := int(request.get_meta("request_id", -1))
	if request_id != _models_request_id:
		# An older reply must not touch the request that replaced it.
		_release_request(request)
		return
	_release_request(request)
	if result == HTTPRequest.RESULT_REDIRECT_LIMIT_REACHED:
		models_failed.emit("the server tried to redirect the request; redirects are refused")
		return
	if response_code >= 300 and response_code < 400:
		models_failed.emit("the server tried to redirect the request (HTTP %d); redirects are refused" % response_code)
		return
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
	var problem := GuideProviders.endpoint_error(provider_id, base_url)
	if not problem.is_empty():
		stream_failed.emit(problem)
		return
	if model.strip_edges().is_empty():
		stream_failed.emit("choose a model first")
		return
	if GuideProviders.needs_key(provider_id) and effective_key().is_empty():
		stream_failed.emit("this provider needs an API key; set %s or paste a key" % str(GuideProviders.describe(provider_id).get("key_env", "the key")))
		return

	# Freeze the request now. Later settings changes cannot alter it.
	_req_provider = provider_id
	_req_model = model.strip_edges()
	_req_key = effective_key()
	_req_format = GuideProviders.stream_format(provider_id)

	_allowed = allowed_source_ids.duplicate()
	_text = ""
	_receive = PackedByteArray()
	_finished = false
	_request_sent = false
	_idle_time = 0.0
	_elapsed = 0.0
	_format = _req_format

	var url := GuideProviders.chat_url(_req_provider, base_url)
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
	_req_path = str(parts["path"])
	_state = STATE_CONNECTING
	stream_started.emit()


func cancel() -> void:
	if _state == STATE_IDLE:
		return
	if _client != null:
		_client.close()
		_client = null
	_state = STATE_IDLE
	stream_cancelled.emit()


## poll() returns an Error, not a status. Check it, then read get_status().
func _process(delta: float) -> void:
	if _state == STATE_IDLE or _client == null:
		return
	_idle_time += delta
	_elapsed += delta
	if _elapsed > RESPONSE_BUDGET:
		_fail("the answer took longer than %d seconds; cancel and ask a smaller question" % int(RESPONSE_BUDGET))
		return
	if _idle_time > request_timeout:
		_fail("the provider did not answer within %d seconds" % int(request_timeout))
		return
	var error := _client.poll()
	if error != OK:
		_fail("the connection failed (%s)" % error_string(error))
		return
	match _client.get_status():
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
	var body := GuideProviders.chat_body(_req_provider, _req_model, _messages, true)
	var headers := GuideProviders.headers(_req_provider, _req_key, true)
	var error := _client.request(HTTPClient.METHOD_POST, _req_path, headers, JSON.stringify(body))
	if error != OK:
		_fail("could not send the request (%s)" % error_string(error))


var _messages: Array = []


func _read_body() -> void:
	if _client == null:
		return
	var code := _client.get_response_code()
	if code != 200:
		_fail("provider returned HTTP %d" % code)
		return
	var chunk := _client.read_response_body_chunk()
	if chunk.size() > 0:
		# Only bytes count as activity. A stalled body still hits the timeout.
		_idle_time = 0.0
		_receive.append_array(chunk)
		_drain_lines()
	if _client == null:
		# The stream finished or failed inside _drain_lines().
		return
	if _client.get_status() == HTTPClient.STATUS_CONNECTED:
		# The server kept the socket open but the body is complete.
		_finish()


## Decodes complete lines only, so a multi-byte character split across two TCP
## chunks stays intact in the byte buffer until its line arrives.
func _drain_lines() -> void:
	var start := 0
	while true:
		var newline := _receive.find(10, start)
		if newline < 0:
			break
		var line := _receive.slice(start, newline).get_string_from_utf8().strip_edges()
		start = newline + 1
		if _handle_line(line):
			return
	if start > 0:
		_receive = _receive.slice(start)


func _handle_line(line: String) -> bool:
	var parsed := StreamParser.parse_line(line, _format)
	if parsed.has("error"):
		_fail(str(parsed["error"]))
		return true
	var text := str(parsed.get("text", ""))
	if not text.is_empty():
		_text += text
		token.emit(text)
	if bool(parsed.get("done", false)):
		_finish()
		return true
	return false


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
		"provider": _req_provider,
		"model": _req_model,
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


## Splits a URL into host, port, path and whether TLS is needed.
func _split_url(url: String) -> Dictionary:
	var rest := url.strip_edges()
	var tls := false
	if rest.begins_with("https://"):
		tls = true
		rest = rest.substr(8)
	elif rest.begins_with("http://"):
		rest = rest.substr(7)
	else:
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


## Starts a stream with an explicit message list. Kept separate so the caller
## decides what the model sees.
func start_with(messages: Array, allowed_source_ids: Array) -> void:
	_messages = messages
	start(messages, allowed_source_ids)
