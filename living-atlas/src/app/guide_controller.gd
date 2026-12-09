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
signal visibility_changed(visible: bool)

var db: ContentDB
var state: AppState
var service: GuideService
var panel: GuidePanel
var tour: TourRunner

var settings: Dictionary = {}

var _allowed_sources: Array = []
var _testing_connection := false
var _reduced_motion := false


func setup(content: ContentDB, app_state: AppState, guide_service: GuideService, guide_panel: GuidePanel, tour_runner: TourRunner) -> void:
	db = content
	state = app_state
	service = guide_service
	panel = guide_panel
	tour = tour_runner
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
	# A stored key is never loaded: the field is dropped when settings are
	# written, so an old file cannot put a key in memory either.


func provider_status_text() -> String:
	var described := service.describe()
	var key_state := "ready" if service.has_key() else "needs a key"
	return "%s · %s · %s" % [str(described.get("name", "")), str(described.get("base_url", "")), key_state]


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
	service.provider_id = provider_id
	service.base_url = base_url
	service.model = model
	service.set_api_key(key)
	panel.set_status(provider_status_text())
	state.set_guide({"provider_id": provider_id, "base_url": base_url, "model": model})
	service.list_models()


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
		exhibit_id = db.exhibit_ids()[0] if not db.exhibit_ids().is_empty() else ""
		return
	var claim_ids: Array = []
	if not state.claim_id.is_empty():
		claim_ids.append(state.claim_id)
	else:
		for claim in db.claims_for_exhibit(exhibit_id):
			claim_ids.append(str(claim.get("id", "")))
	var built := PromptBuilder.build(db, exhibit_id, claim_ids, panel.level(), question)
	if (built.get("messages", []) as Array).is_empty():
		panel.show_error("the exhibit has no content to ground an answer")
		return
	_allowed_sources = built.get("allowed_source_ids", [])
	panel.begin_answer(question)
	panel.set_streaming(true)
	Speech.stop(Speech.UTTERANCE_GUIDE)
	service.start_with(built.get("messages", []), _allowed_sources)


func _on_token(text: String) -> void:
	if _testing_connection:
		return
	panel.append_token(text)


func _on_stream_finished(result: Dictionary) -> void:
	if _testing_connection:
		_testing_connection = false
		panel.set_status("Connection test: the model answered. %d characters received." % str(result.get("text", "")).length())
		return
	var validated := CitationGuard.validate(str(result.get("text", "")), _allowed_sources)
	var sources: Array = []
	for source_id in validated.get("used", []):
		var source := db.get_source(str(source_id))
		if not source.is_empty():
			sources.append(source)
	panel.set_streaming(false)
	panel.show_answer(validated, sources, CitationGuard.is_grounded(validated))
	panel.set_status("Answered by %s (%s)." % [str(result.get("model", "")), str(result.get("provider", ""))])


func _on_stream_failed(message: String) -> void:
	if _testing_connection:
		_testing_connection = false
		panel.set_status("Connection test failed: %s" % message, true)
		return
	panel.show_error(message)
	panel.set_status("Offline. The exhibit and the scripted tour still work.", true)


func _on_stream_cancelled() -> void:
	if _testing_connection:
		_testing_connection = false
		panel.set_status("Connection test cancelled.")
		return
	panel.set_streaming(false)
	panel.set_status("Cancelled. No text was saved.")


func _on_models_ready(models: Array) -> void:
	panel.set_models(models, service.model)
	if service.model.is_empty() and not models.is_empty():
		service.model = str(models[0])
		state.set_guide({"provider_id": service.provider_id, "base_url": service.base_url, "model": service.model})
		status_changed.emit("model selected")
	panel.set_status("Found %d model(s). Test the connection, then ask a question." % models.size())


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
	if tour.step_count() == 0 or str(tour.tour.get("id", "")) != str(tour_data.get("id", "")):
		tour.load_tour(tour_data)
	return true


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
	_speak_step(step)
	route_requested.emit(route_id, patch)


func _speak_step(step: Dictionary) -> void:
	if not panel.speak_enabled():
		return
	var caption := str(step.get("caption", ""))
	if Speech.available():
		Speech.stop(Speech.UTTERANCE_TOUR)
		Speech.speak(caption, Speech.UTTERANCE_TOUR, 1.0)
	else:
		panel.set_status("No system voice found. Captions are shown instead.")


func set_speech_enabled(enabled: bool) -> void:
	settings["speak_captions"] = enabled
	state.set_guide({"speak_captions": enabled})
	if not enabled:
		Speech.stop(Speech.UTTERANCE_TOUR)
	else:
		_speak_step(tour.current())
	status_changed.emit("speech %s" % ("on" if enabled else "off"))


func speech_enabled() -> bool:
	return panel.speak_enabled()


func current_step() -> Dictionary:
	return tour.current()
