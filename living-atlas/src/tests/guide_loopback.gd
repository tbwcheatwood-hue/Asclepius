extends SceneTree

## End-to-end check of the guide transport against two loopback fixtures:
## a normal SSE answer, an empty answer, and a provider switch mid-stream.
##
## Run through tools/run_guide_loopback.sh, which starts the fixtures. The
## check fails unless the fixture saw a chat POST.

const NORMAL_BASE := "http://127.0.0.1:18801/v1"
const EMPTY_BASE := "http://127.0.0.1:18802/v1"
const EXPECTED_TEXT := "Hello atlas"

var _failures := 0


func _initialize() -> void:
	await _check_answer()
	await _check_empty_answer()
	await _check_provider_switch()
	print("\n----")
	print("guide loopback failures: %d" % _failures)
	print("RESULT: %s" % ("PASS" if _failures == 0 else "FAIL"))
	quit(0 if _failures == 0 else 1)


func _check_answer() -> void:
	var service := _service(NORMAL_BASE)
	var result := await _stream(service)
	if result.has("failed"):
		_fail("normal answer: " + str(result["failed"]))
	elif str(result.get("text", "")) != EXPECTED_TEXT:
		_fail("normal answer: text was %s" % JSON.stringify(result.get("text", "")))
	elif str(result.get("provider", "")) != GuideProviders.LM_STUDIO:
		_fail("normal answer: provider was %s" % str(result.get("provider", "")))
	else:
		_pass("normal answer received: " + str(result.get("text", "")))
	service.free()


func _check_empty_answer() -> void:
	var service := _service(EMPTY_BASE)
	var result := await _stream(service)
	if result.has("failed"):
		_fail("empty answer: " + str(result["failed"]))
		service.free()
		return
	var text := str(result.get("text", ""))
	if not text.is_empty():
		_fail("empty answer: expected no text, got %s" % text)
	elif bool(GuideController.connection_test_message(result).get("ok", true)):
		_fail("empty answer: the connection test passed with no text")
	else:
		_pass("empty answer fails the connection test")
	service.free()


func _check_provider_switch() -> void:
	var service := _service(NORMAL_BASE)
	var events: Array = []
	service.stream_finished.connect(func(result: Dictionary) -> void: events.append(result))
	service.stream_failed.connect(func(message: String) -> void: events.append({"failed": message}))
	service.start_with([{"role": "user", "content": "hi"}], [])
	# Change every setting the request uses, before any token can arrive.
	service.provider_id = GuideProviders.OLLAMA
	service.base_url = EMPTY_BASE
	service.model = "other-model"
	var result := await _wait(events)
	if result.has("failed"):
		_fail("provider switch: " + str(result["failed"]))
	elif str(result.get("text", "")) != EXPECTED_TEXT:
		_fail("provider switch: the switch changed the answer (%s)" % str(result.get("text", "")))
	elif str(result.get("provider", "")) != GuideProviders.LM_STUDIO or str(result.get("model", "")) != "fixture-model":
		_fail("provider switch: the result was relabelled as %s/%s" % [str(result.get("provider", "")), str(result.get("model", ""))])
	else:
		_pass("a provider switch does not change the running request")
	service.free()


func _service(base: String) -> GuideService:
	var service := GuideService.new()
	root.add_child(service)
	service.provider_id = GuideProviders.LM_STUDIO
	service.base_url = base
	service.model = "fixture-model"
	return service


func _stream(service: GuideService) -> Dictionary:
	var events: Array = []
	service.stream_finished.connect(func(result: Dictionary) -> void: events.append(result))
	service.stream_failed.connect(func(message: String) -> void: events.append({"failed": message}))
	service.start_with([{"role": "user", "content": "hi"}], [])
	return await _wait(events)


func _wait(events: Array) -> Dictionary:
	for _frame in 900:
		await process_frame
		if not events.is_empty():
			return events[0]
	return {"failed": "timeout"}


func _pass(message: String) -> void:
	print("ok   " + message)


func _fail(message: String) -> void:
	_failures += 1
	print("FAIL " + message)
