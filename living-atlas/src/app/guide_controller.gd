class_name GuideController
extends Node

## Owns the guide route: provider settings, the streamed answer, the citation
## guard, the scripted tour and speech.
##
## The guide cannot navigate, write content or change settings. When a tour step
## asks for a route, this object emits `route_requested` and the shell routes;
## the model has no handle on that path.

signal status_changed(text: String)
signal route_requested(route_id: String, patch: Dictionary)
signal action_requested(action: Dictionary)
signal visibility_changed(visible: bool)

var db: ContentDB
var state: AppState
var service: GuideService
var panel: GuidePanel
var tour: TourRunner
var speech := SpeechService.new()
var retriever := LocalRetriever.new()

var settings: Dictionary = {}

var _allowed_sources: Array = []
var _testing_connection := false
var _reduced_motion := false
var _speech_buffer := ""
var _paused_tour_for_question := false
var _retrieved: Array = []
var _asked_question := ""
var _loaded_tour_exhibit_id := ""


func setup(content: ContentDB, app_state: AppState, guide_service: GuideService, guide_panel: GuidePanel, tour_runner: TourRunner) -> void:
	db = content
	state = app_state
	service = guide_service
	panel = guide_panel
	tour = tour_runner
	speech.name = "SpeechService"
	if speech.get_parent() == null:
		add_child(speech)
	retriever.build(db)
	speech.state_changed.connect(func(text: String) -> void: panel.set_status(text))
	speech.failed.connect(func(message: String) -> void: panel.set_status(message, true))
	for provider_id in GuideProviders.ids():
		panel.add_provider(str(provider_id), str(GuideProviders.describe(str(provider_id)).get("name", provider_id)))
	_wire()


func _wire() -> void:
	panel.ask_requested.connect(ask)
	panel.cancel_requested.connect(func() -> void: service.cancel())
	panel.provider_changed.connect(apply_provider)
	panel.refresh_models_requested.connect(func() -> void: service.list_models())
	panel.test_requested.connect(test_connection)
	panel.tour_action.connect(tour_action)
	panel.speak_toggled.connect(set_speech_enabled)
	panel.voice_changed.connect(apply_voice)
	panel.resume_requested.connect(resume_after_question)
	panel.close_requested.connect(func() -> void: set_visible(false))

	service.models_ready.connect(_on_models_ready)
	service.models_failed.connect(_on_models_failed)
	service.stream_started.connect(func() -> void:
		panel.set_streaming(true)
		panel.set_status("Streaming from %s..." % service.describe().get("name", "provider")))
	service.token.connect(_on_token)
	service.stream_finished.connect(_on_stream_finished)
	service.stream_failed.connect(_on_stream_failed)
	service.stream_cancelled.connect(_on_stream_cancelled)

	tour.step_changed.connect(_on_tour_step)
	tour.playback_changed.connect(panel.set_play_state)
	tour.finished.connect(func() -> void: panel.set_status("Tour finished. Use Next or Back to revisit a step."))


func apply_settings(stored: Dictionary) -> void:
	settings = stored
	if settings.has("provider"):
		var provider: Dictionary = settings["provider"]
		service.provider_id = str(provider.get("provider_id", GuideProviders.LM_STUDIO))
		service.base_url = str(provider.get("base_url", ""))
		service.model = str(provider.get("model", ""))
		panel.set_provider_values(service.provider_id,
			str(GuideProviders.describe(service.provider_id).get("base", "")), service.model)
		panel.set_status(provider_status_text())
	if settings.has("speak_captions"):
		panel.set_speak_enabled(bool(settings["speak_captions"]))
	var voice: Dictionary = settings.get("speech", {})
	apply_voice(str(voice.get("mode", "auto")), str(voice.get("url", "")),
		str(voice.get("piper_binary", "")), str(voice.get("piper_model", "")))
	# A stored key is never loaded: the field is dropped when settings are
	# written, so an old file cannot put a key in memory either.


func provider_status_text() -> String:
	var described := service.describe()
	var key_state := "ready" if service.has_key() else "needs a key"
	return "%s · %s · %s" % [str(described.get("name", "")), str(described.get("base_url", "")), key_state]


## Rebuilds the offline index after packs change. Cheap: a few dozen records.
func refresh_index() -> void:
	retriever.build(db)
	if panel != null:
		panel.set_status("Offline index: %d records from the active packs." % retriever.size())


func apply_voice(mode_id: String, url: String, piper_binary: String, piper_model: String) -> void:
	speech.set_mode_id(mode_id)
	speech.http_url = url.strip_edges()
	speech.piper_binary = piper_binary.strip_edges()
	speech.piper_model = piper_model.strip_edges()
	settings["speech"] = {"mode": speech.mode_id(), "url": speech.http_url,
		"piper_binary": speech.piper_binary, "piper_model": speech.piper_model}
	panel.set_voice_state(speech.mode_id(), speech.http_url, speech.piper_binary, speech.piper_model, speech.describe())
	state.set_guide({"speech_mode": speech.mode_id()})


func set_visible(visible: bool) -> void:
	if panel.visible == visible:
		return
	panel.visible = visible
	if visible:
		panel.set_status(provider_status_text())
	visibility_changed.emit(visible)


func toggle() -> void:
	set_visible(not panel.visible)


func is_visible() -> bool:
	return panel.visible


func set_reduced_motion(enabled: bool) -> void:
	_reduced_motion = enabled
	if enabled:
		tour.playing = false
		panel.set_play_state(false)


func apply_provider(provider_id: String, base_url: String, model: String, key: String) -> void:
	if service.is_streaming():
		panel.set_status("Finish or cancel the answer before changing the provider.", true)
		return
	var problem := GuideProviders.endpoint_error(provider_id, base_url)
	if not problem.is_empty():
		panel.set_status(problem, true)
		return
	service.provider_id = provider_id
	service.base_url = GuideProviders.normalize_base(base_url)
	service.model = model
	service.set_api_key(key)
	panel.set_status(provider_status_text())
	state.set_guide({"provider_id": provider_id, "base_url": service.base_url, "model": model})
	service.list_models()


## The connection test only passes on a non-empty answer. Model discovery on
## its own is not proof that the model can generate text.
static func connection_test_message(result: Dictionary) -> Dictionary:
	var text := str(result.get("text", "")).strip_edges()
	if text.is_empty():
		return {"ok": false, "message": "Connection test failed: the model answered with no text."}
	return {"ok": true, "message": "Connection test: the model answered with %d characters." % text.length()}


func test_connection() -> void:
	_testing_connection = true
	panel.set_status("Testing %s at %s..." % [
		str(service.describe().get("name", "")), str(service.describe().get("base_url", ""))])
	service.start_with(PromptBuilder.connection_test(), [])


func ask(question: String) -> void:
	if service.is_streaming():
		return
	var exhibit_id := state.exhibit_id
	if exhibit_id.is_empty() or db.get_exhibit(exhibit_id).is_empty():
		exhibit_id = str(db.exhibit_ids()[0]) if not db.exhibit_ids().is_empty() else ""
	if exhibit_id.is_empty():
		panel.set_status("Open an exhibit first: the guide answers from the selected exhibit.", true)
		return
	var claim_ids: Array = []
	if not state.claim_id.is_empty():
		claim_ids.append(state.claim_id)
	else:
		for claim in db.claims_for_exhibit(exhibit_id):
			claim_ids.append(str(claim.get("id", "")))
	# Asking a question mid-tour pauses the expedition, so the answer is heard
	# at the stop it is about. Resume is one button away.
	if tour.playing:
		tour.toggle_play()
		_paused_tour_for_question = true
	var built := PromptBuilder.build(db, exhibit_id, claim_ids, panel.level(), question)
	if (built.get("messages", []) as Array).is_empty():
		panel.show_error("the exhibit has no content to ground an answer")
		return
	_allowed_sources = built.get("allowed_source_ids", [])
	_asked_question = question
	_retrieved = retriever.search(question, 4)
	var messages: Array = built.get("messages", [])
	if not _retrieved.is_empty():
		messages.insert(messages.size() - 1, {"role": "user", "content": _retrieval_context()})
	panel.begin_answer(question)
	panel.set_streaming(true)
	speech.stop()
	_speech_buffer = ""
	service.start_with(messages, _allowed_sources)


## Grounding snippets from the local index, with their record ids, so the model
## can point at a real record even when the answer goes beyond this exhibit.
func _retrieval_context() -> String:
	var lines := PackedStringArray()
	lines.append("Records from the loaded packs that match the question (local keyword index, not a summary):")
	for result in _retrieved:
		lines.append("- (%s:%s) %s" % [str(result.get("kind", "")), str(result.get("id", "")), str(result.get("snippet", ""))])
	return "\n".join(lines)


func _speak_answer(text: String) -> void:
	if not panel.speak_enabled() or text.strip_edges().is_empty():
		return
	if not speech.available():
		panel.set_status("No voice available. The answer is captioned in the panel.")
		return
	speech.speak(text)


func _on_token(text: String) -> void:
	if _testing_connection:
		return
	panel.append_token(text)
	if not panel.speak_enabled():
		return
	# Sentence-level streaming: speak as soon as a sentence is complete.
	_speech_buffer += text
	var step := SentenceChunker.split(_speech_buffer)
	_speech_buffer = str(step.get("rest", ""))
	var sentences: Array = step.get("sentences", [])
	if not sentences.is_empty():
		speech.queue_sentences(sentences)


func _on_stream_finished(result: Dictionary) -> void:
	if _testing_connection:
		_testing_connection = false
		panel.set_streaming(false)
		var verdict := connection_test_message(result)
		panel.set_status(str(verdict.get("message", "")), not bool(verdict.get("ok", false)))
		return
	var parsed := ToolProtocol.parse(str(result.get("text", "")))
	var validated := CitationGuard.validate(str(parsed.get("text", "")), _allowed_sources)
	var sources: Array = []
	for source_id in validated.get("used", []):
		var source := db.get_source(str(source_id))
		if not source.is_empty():
			sources.append(source)
	panel.set_streaming(false)
	panel.show_answer(validated, sources, CitationGuard.is_grounded(validated))
	var pills := _run_tools(parsed)
	panel.show_actions(pills)
	# The last sentence may have no full stop yet; speak it now the stream ended.
	var tail := _speech_buffer.strip_edges()
	_speech_buffer = ""
	if panel.speak_enabled() and not tail.is_empty():
		speech.queue_sentences(SentenceChunker.split_all(tail))
	if _paused_tour_for_question:
		panel.set_paused(true)
		_paused_tour_for_question = false
	panel.set_status("Answered by %s (%s)." % [str(result.get("model", "")), str(result.get("provider", ""))])


## Validates and runs the tool calls a model asked for. Every call is checked
## against the loaded packs; a refused call is shown, never hidden.
func _run_tools(parsed: Dictionary) -> Array:
	var pills: Array = []
	for message in parsed.get("errors", []):
		pills.append("Refused: %s" % str(message))
	for call in parsed.get("calls", []):
		var checked := ToolProtocol.validate(call, db)
		if not bool(checked.get("ok", false)):
			pills.append("Refused: %s" % str(checked.get("reason", "invalid action")))
			continue
		pills.append(str(checked.get("label", "Acted")))
		action_requested.emit(checked.get("action", {}))
	return pills


func _on_stream_failed(message: String) -> void:
	panel.set_streaming(false)
	if _testing_connection:
		_testing_connection = false
		panel.set_status("Connection test failed: %s" % message, true)
		return
	if _retrieved.is_empty():
		panel.show_error(message)
	else:
		# Offline is a supported state: show the records the local index found.
		panel.show_offline_results(_asked_question, _retrieved)
	panel.set_status("Offline. Showing local index results; the exhibit and the tour still work.", true)
	if _paused_tour_for_question:
		panel.set_paused(true)
		_paused_tour_for_question = false


func _on_stream_cancelled() -> void:
	panel.set_streaming(false)
	if _testing_connection:
		_testing_connection = false
		panel.set_status("Connection test cancelled.")
		return
	panel.set_status("Cancelled. No text was saved.")


func _on_models_ready(models: Array) -> void:
	panel.set_models(models, service.model)
	if models.is_empty():
		return
	# The panel may pick the first row when the old model is gone. Follow the
	# panel, so the model shown and the model asked are the same one.
	var chosen := panel.current_model()
	if chosen.is_empty():
		chosen = str(models[0])
	if chosen != service.model:
		service.model = chosen
		state.set_guide({"provider_id": service.provider_id, "base_url": service.base_url, "model": service.model})
		status_changed.emit("model selected")
	panel.set_status("Found %d model(s). Model: %s. Test the connection, then ask a question." % [models.size(), chosen])


func _on_models_failed(message: String) -> void:
	panel.set_status("No model server: %s. The exhibit and the tour work without it." % message, true)


# --- tour --------------------------------------------------------------------

## Loads the tour of the current exhibit the first time it is used.
func ensure_tour() -> bool:
	var exhibit := db.get_exhibit(state.exhibit_id)
	var tour_data: Dictionary = exhibit.get("tour", {})
	if tour_data.is_empty():
		# A pack without a tour is allowed (Andean does have one, but a user
		# pack may not). Say so instead of showing empty controls.
		panel.set_status("This exhibit has no scripted tour. The globe, gallery and lab still work.", true)
		return false
	if needs_tour_reload(tour_data):
		tour.load_tour(tour_data)
		_loaded_tour_exhibit_id = state.exhibit_id
	return true


## True when the loaded script is not the one for the current exhibit. A pack
## may leave the tour id empty (or reuse one), so the exhibit it came from is
## compared as well; otherwise a second exhibit would show the first tour.
func needs_tour_reload(tour_data: Dictionary) -> bool:
	if tour.step_count() == 0:
		return true
	if str(tour.tour.get("id", "")) != str(tour_data.get("id", "")):
		return true
	return _loaded_tour_exhibit_id != state.exhibit_id


func tour_action(action: String) -> void:
	if not panel.visible:
		set_visible(true)
	if not ensure_tour():
		return
	match action:
		"start":
			tour.start()
			panel.set_play_state(true)
			if _reduced_motion:
				tour.playing = false
				panel.set_status("Reduced motion is on, so the tour waits for Next.")
		"play":
			tour.toggle_play()
		"next":
			tour.next()
		"back":
			tour.previous()
		"replay":
			_speak_step(tour.current())
		"pause":
			if tour.playing:
				tour.toggle_play()
	var parts := action.split(":")
	if parts.size() == 2 and parts[0] == "speed":
		tour.speed = clampf(float(parts[1]), 0.25, 4.0)
		panel.set_status("Tour speed set to %.2fx." % tour.speed)
	if parts.size() == 2 and parts[0] == "goto":
		jump_to(parts[1])


## Branch choice: jump to a named step. Only steps in the loaded script count.
func jump_to(step_id: String) -> bool:
	var steps: Array = tour.tour.get("steps", [])
	for index in steps.size():
		if str((steps[index] as Dictionary).get("id", "")) == step_id:
			tour.index = index
			_on_tour_step(index, steps[index])
			return true
	panel.set_status("No tour step with id %s in this script." % step_id, true)
	return false


func _on_tour_step(index: int, step: Dictionary) -> void:
	var patch := {"exhibit_id": state.exhibit_id}
	if step.has("claim_id"):
		patch["selected_claim_id"] = str(step["claim_id"])
	if step.has("media_id"):
		patch["active_media_id"] = str(step["media_id"])
	if step.has("hotspot_id"):
		patch["active_hotspot_id"] = str(step["hotspot_id"])
	if step.has("year"):
		patch["timeline_year"] = int(step["year"])
	var route_id := str(step.get("route", "globe"))
	if step.has("year"):
		state.set_year(int(step["year"]))
	if step.has("claim_id"):
		state.select_claim(str(step["claim_id"]))
	if step.has("media_id") or step.has("hotspot_id"):
		state.select_artifact(state.exhibit_id, str(step.get("media_id", state.media_id)), str(step.get("hotspot_id", "")))
	panel.show_tour_step(index, step, tour.step_count())
	panel.set_play_state(tour.playing)
	panel.show_choices(step.get("choices", []))
	_speak_step(step)
	route_requested.emit(route_id, patch)


func _speak_step(step: Dictionary) -> void:
	if not panel.speak_enabled():
		return
	var caption := str(step.get("caption", ""))
	if speech.available():
		speech.speak(caption)
	else:
		panel.set_status("No voice found. Captions are shown instead.")


## Resumes the tour that a question paused. Nothing plays until the learner asks.
func resume_after_question() -> void:
	panel.set_paused(false)
	if tour.step_count() == 0 or not _paused_tour_for_question and not panel.visible:
		return
	_paused_tour_for_question = false
	if not tour.playing and not _reduced_motion:
		tour.toggle_play()
	panel.set_status("Tour resumed.")


func set_speech_enabled(enabled: bool) -> void:
	settings["speak_captions"] = enabled
	state.set_guide({"speak_captions": enabled})
	if not enabled:
		speech.stop()
	else:
		_speak_step(tour.current())
	status_changed.emit("speech %s" % ("on" if enabled else "off"))


func speech_enabled() -> bool:
	return panel.speak_enabled()


func current_step() -> Dictionary:
	return tour.current()
