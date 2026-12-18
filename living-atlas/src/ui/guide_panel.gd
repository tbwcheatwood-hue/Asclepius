class_name GuidePanel
extends Control

## The guide: provider settings, a question box, streamed narration, captions,
## a transcript, and the scripted tour controls.
##
## This panel never changes the route or the selection. It asks; the app decides.

signal ask_requested(question: String)
signal cancel_requested()
signal provider_changed(provider_id: String, base_url: String, model: String, key: String)
signal refresh_models_requested()
signal test_requested()
signal tour_action(action: String)
signal speak_toggled(enabled: bool)
signal voice_changed(mode_id: String, url: String, piper_binary: String, piper_model: String)
signal resume_requested()
signal open_source(source_id: String)
signal close_requested()

var _provider_select: OptionButton
var _base_url: LineEdit
var _model_select: OptionButton
var _refresh_button: Button
var _key_edit: LineEdit
var _level_select: OptionButton
var _status: Label
var _question: LineEdit
var _ask_button: Button
var _cancel_button: Button
var _transcript: RichTextLabel
var _sources: RichTextLabel
var _tour_card: PanelContainer
var _tour_title: Label
var _tour_caption: RichTextLabel
var _tour_play: Button
var _tour_progress: Label
var _speak: CheckButton
var _voice_status: Label
var _voice_mode: OptionButton
var _voice_url: LineEdit
var _piper_binary: LineEdit
var _piper_model: LineEdit
var _resume: Button
var _choices: HBoxContainer
var _offline_note: Label
var _answer := ""
var _last_question := ""
var _streaming := false


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_RIGHT_WIDE)
	offset_left = -470
	offset_top = 84
	offset_bottom = -24
	offset_right = -20
	mouse_filter = Control.MOUSE_FILTER_PASS
	_build()


func _build() -> void:
	var panel := PanelContainer.new()
	panel.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	add_child(panel)
	var scroll := ScrollContainer.new()
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	panel.add_child(scroll)
	var column := VBoxContainer.new()
	column.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	column.add_theme_constant_override("separation", 8)
	scroll.add_child(column)

	var head := HBoxContainer.new()
	head.add_child(AppTheme.heading("Guide", 18))
	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(spacer)
	var close := Button.new()
	close.text = "Close"
	close.pressed.connect(func() -> void: close_requested.emit())
	head.add_child(close)
	column.add_child(head)

	_status = AppTheme.caption("Guide panel. No model connected yet.")
	column.add_child(_status)
	_offline_note = AppTheme.caption("Everything in this app works without a model: the globe, the gallery, the lab and the scripted tour.")
	column.add_child(_offline_note)

	var provider_row := HBoxContainer.new()
	provider_row.add_theme_constant_override("separation", 6)
	_provider_select = OptionButton.new()
	_provider_select.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	provider_row.add_child(_provider_select)
	_refresh_button = Button.new()
	_refresh_button.text = "Find models"
	_refresh_button.pressed.connect(func() -> void: refresh_models_requested.emit())
	provider_row.add_child(_refresh_button)
	column.add_child(provider_row)

	_base_url = LineEdit.new()
	_base_url.placeholder_text = "Endpoint base URL (loopback by default)"
	column.add_child(_base_url)

	var model_row := HBoxContainer.new()
	model_row.add_theme_constant_override("separation", 6)
	_model_select = OptionButton.new()
	_model_select.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	model_row.add_child(_model_select)
	var test := Button.new()
	test.text = "Test"
	test.pressed.connect(func() -> void: test_requested.emit())
	model_row.add_child(test)
	column.add_child(model_row)

	_key_edit = LineEdit.new()
	_key_edit.secret = true
	_key_edit.placeholder_text = "API key (kept in memory, not saved)"
	column.add_child(_key_edit)

	var level_row := HBoxContainer.new()
	level_row.add_theme_constant_override("separation", 6)
	var level_label := Label.new()
	level_label.text = "Level"
	level_row.add_child(level_label)
	_level_select = OptionButton.new()
	_level_select.add_item("Kid")
	_level_select.add_item("General")
	_level_select.add_item("Advanced")
	_level_select.select(1)
	level_row.add_child(_level_select)
	column.add_child(level_row)

	_provider_select.item_selected.connect(func(_i: int) -> void: _emit_provider())
	_base_url.text_submitted.connect(func(_t: String) -> void: _emit_provider())
	_model_select.item_selected.connect(func(_i: int) -> void: _emit_provider())
	_key_edit.text_submitted.connect(func(_t: String) -> void: _emit_provider())

	column.add_child(AppTheme.divider())

	var quick := HBoxContainer.new()
	quick.add_theme_constant_override("separation", 6)
	var explain := Button.new()
	explain.text = "Explain this object"
	explain.pressed.connect(func() -> void: ask_requested.emit("Explain this object at the current level. Say what is documented and what is inferred."))
	quick.add_child(explain)
	var why := Button.new()
	why.text = "Why do researchers think that?"
	why.pressed.connect(func() -> void: ask_requested.emit("Why do researchers think that? Point to the study, what it measured, and what it does not establish."))
	quick.add_child(why)
	column.add_child(quick)

	var question_row := HBoxContainer.new()
	question_row.add_theme_constant_override("separation", 6)
	_question = LineEdit.new()
	_question.placeholder_text = "Ask about this exhibit"
	_question.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_question.text_submitted.connect(func(_t: String) -> void: _submit())
	question_row.add_child(_question)
	_ask_button = Button.new()
	_ask_button.text = "Ask"
	_ask_button.pressed.connect(_submit)
	question_row.add_child(_ask_button)
	_cancel_button = Button.new()
	_cancel_button.text = "Cancel"
	_cancel_button.disabled = true
	_cancel_button.pressed.connect(func() -> void: cancel_requested.emit())
	question_row.add_child(_cancel_button)
	column.add_child(question_row)

	_transcript = RichTextLabel.new()
	_transcript.bbcode_enabled = true
	_transcript.custom_minimum_size = Vector2(0, 170)
	_transcript.fit_content = false
	_transcript.scroll_active = true
	_transcript.text = "[color=#9cb0c6]Answers appear here with their sources. Citations that are not in the exhibit are removed before display.[/color]"
	column.add_child(_transcript)

	_sources = RichTextLabel.new()
	_sources.bbcode_enabled = true
	_sources.fit_content = true
	_sources.scroll_active = false
	_sources.custom_minimum_size = Vector2(0, 30)
	_sources.meta_clicked.connect(func(meta: Variant) -> void: open_source.emit(str(meta)))
	column.add_child(_sources)

	column.add_child(AppTheme.divider())
	column.add_child(AppTheme.heading("Scripted tour", 15))
	_tour_card = PanelContainer.new()
	column.add_child(_tour_card)
	var tour_column := VBoxContainer.new()
	tour_column.add_theme_constant_override("separation", 6)
	_tour_card.add_child(tour_column)
	_tour_title = AppTheme.heading("Not started", 14)
	tour_column.add_child(_tour_title)
	_tour_caption = RichTextLabel.new()
	_tour_caption.bbcode_enabled = true
	_tour_caption.fit_content = true
	_tour_caption.scroll_active = false
	_tour_caption.custom_minimum_size = Vector2(0, 54)
	_tour_caption.text = "[color=#9cb0c6]A reviewed script with captions. No model needed.[/color]"
	tour_column.add_child(_tour_caption)
	var tour_buttons := HBoxContainer.new()
	tour_buttons.add_theme_constant_override("separation", 6)
	for entry in [
		{"text": "Take a tour", "action": "start"},
		{"text": "Back", "action": "back"},
		{"text": "Play", "action": "play"},
		{"text": "Next", "action": "next"},
	]:
		var button := Button.new()
		button.text = str(entry["text"])
		var action := str(entry["action"])
		button.pressed.connect(func() -> void: tour_action.emit(action))
		tour_buttons.add_child(button)
	tour_column.add_child(tour_buttons)
	_tour_play = tour_buttons.get_child(2) as Button
	var speed_row := HBoxContainer.new()
	speed_row.add_theme_constant_override("separation", 6)
	var speed_label := Label.new()
	speed_label.text = "Speed"
	speed_row.add_child(speed_label)
	var speed_select := OptionButton.new()
	var speeds := [[0.75, "0.75x"], [1.0, "1x"], [1.5, "1.5x"], [2.0, "2x"]]
	for entry in speeds:
		speed_select.add_item(str(entry[1]))
		speed_select.set_item_metadata(speed_select.item_count - 1, float(entry[0]))
	speed_select.select(1)
	speed_select.item_selected.connect(func(index: int) -> void:
		tour_action.emit("speed:%s" % str(speed_select.get_item_metadata(index))))
	speed_row.add_child(speed_select)
	var replay := Button.new()
	replay.text = "Replay caption"
	replay.pressed.connect(func() -> void: tour_action.emit("replay"))
	speed_row.add_child(replay)
	tour_column.add_child(speed_row)
	_tour_progress = AppTheme.caption("")
	tour_column.add_child(_tour_progress)
	_choices = HBoxContainer.new()
	_choices.add_theme_constant_override("separation", 6)
	tour_column.add_child(_choices)
	_resume = Button.new()
	_resume.text = "Resume tour"
	_resume.visible = false
	_resume.pressed.connect(func() -> void: resume_requested.emit())
	tour_column.add_child(_resume)

	_speak = CheckButton.new()
	_speak.text = "Speak captions with the system voice"
	_speak.toggled.connect(func(on: bool) -> void: speak_toggled.emit(on))
	column.add_child(_speak)

	var voice_row := HBoxContainer.new()
	voice_row.add_theme_constant_override("separation", 6)
	var voice_label := Label.new()
	voice_label.text = "Voice"
	voice_row.add_child(voice_label)
	_voice_mode = OptionButton.new()
	for entry in [["auto", "Auto"], ["http", "HTTP server"], ["piper", "Piper"], ["os", "System"], ["off", "Off"]]:
		_voice_mode.add_item(str(entry[1]))
		_voice_mode.set_item_metadata(_voice_mode.item_count - 1, str(entry[0]))
	_voice_mode.item_selected.connect(func(_i: int) -> void: _emit_voice())
	voice_row.add_child(_voice_mode)
	column.add_child(voice_row)

	_voice_url = LineEdit.new()
	_voice_url.placeholder_text = "http://127.0.0.1:8880/v1/audio/speech (leave empty to use the system voice)"
	_voice_url.text_submitted.connect(func(_t: String) -> void: _emit_voice())
	column.add_child(_voice_url)

	var piper_row := HBoxContainer.new()
	piper_row.add_theme_constant_override("separation", 6)
	_piper_binary = LineEdit.new()
	_piper_binary.placeholder_text = "piper binary (optional)"
	_piper_binary.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_piper_binary.text_submitted.connect(func(_t: String) -> void: _emit_voice())
	piper_row.add_child(_piper_binary)
	_piper_model = LineEdit.new()
	_piper_model.placeholder_text = ".onnx voice model"
	_piper_model.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_piper_model.text_submitted.connect(func(_t: String) -> void: _emit_voice())
	piper_row.add_child(_piper_model)
	column.add_child(piper_row)

	_voice_status = AppTheme.caption("Voice: system voice if one is installed. Captions always stay on screen.")
	column.add_child(_voice_status)


func _emit_provider() -> void:
	var provider_id := current_provider()
	provider_changed.emit(provider_id, _base_url.text, current_model(), _key_edit.text)


func _submit() -> void:
	var text := _question.text.strip_edges()
	if text.is_empty():
		return
	_last_question = text
	_question.text = ""
	ask_requested.emit(text)


func add_provider(provider_id: String, label: String) -> void:
	_provider_select.add_item(label)
	_provider_select.set_item_metadata(_provider_select.item_count - 1, provider_id)


func current_provider() -> String:
	if _provider_select.selected < 0:
		return "lm_studio"
	return str(_provider_select.get_item_metadata(_provider_select.selected))


func current_model() -> String:
	if _model_select.selected < 0:
		return ""
	return _model_select.get_item_text(_model_select.selected)


func level() -> String:
	match _level_select.selected:
		0:
			return "kid"
		1:
			return "general"
	return "advanced"


func set_provider_values(provider_id: String, base_url: String, model: String) -> void:
	for index in _provider_select.item_count:
		if str(_provider_select.get_item_metadata(index)) == provider_id:
			_provider_select.select(index)
			break
	_base_url.text = base_url
	if not model.is_empty():
		_model_select.add_item(model)
		_model_select.select(0)


func set_models(models: Array, selected := "") -> void:
	_model_select.clear()
	for model in models:
		_model_select.add_item(str(model))
	if models.is_empty():
		return
	var index := models.find(selected)
	_model_select.select(0 if index < 0 else index)


func set_status(text: String, error := false) -> void:
	_status.text = text
	_status.add_theme_color_override("font_color", AppTheme.DANGER if error else AppTheme.MUTED)


func set_streaming(streaming: bool) -> void:
	_streaming = streaming
	_ask_button.disabled = streaming
	_cancel_button.disabled = not streaming
	_refresh_button.disabled = streaming


func begin_answer(question: String) -> void:
	_answer = ""
	_last_question = question
	_transcript.text = "[b]You:[/b] " + _escape(question) + "\n\n[b]Guide:[/b] "
	_sources.text = ""


func append_token(text: String) -> void:
	_answer += text
	if _streaming:
		_transcript.text = "[b]You:[/b] " + _escape(_last_question) + "\n\n[b]Guide:[/b] " + _escape(_answer)


func show_answer(validated: Dictionary, sources: Array, grounded: bool) -> void:
	set_streaming(false)
	var body := _escape(str(validated.get("text", "")))
	var note := ""
	if not validated.get("clean", true):
		note = "\n\n[color=#f0786b]Removed %d citation(s) that are not in this exhibit: %s[/color]" % [
			validated.get("dropped", []).size(), ", ".join(validated.get("dropped", []))]
	if not grounded:
		note += "\n\n[color=#f9c759]This answer cites no source from the exhibit. Treat it as unsourced.[/color]"
	elif not sources.is_empty():
		# A tag is a place to check, not proof. Say so next to the answer.
		note += "\n\n[color=#9cb0c6]Cites %d source(s). A citation shows where to check; it does not prove the claim.[/color]" % sources.size()
	_transcript.text = "[b]You:[/b] " + _escape(_last_question) + "\n\n[b]Guide:[/b] " + body + note
	var links := PackedStringArray()
	for source in sources:
		links.append("[url=%s]%s[/url]" % [str(source.get("id", "")), _escape(str(source.get("title", "")))])
	if links.is_empty():
		_sources.text = "[color=#9cb0c6]No linked source in this answer.[/color]"
	else:
		_sources.text = "[b]Sources[/b]\n" + "\n".join(links)


func show_error(message: String) -> void:
	set_streaming(false)
	_transcript.text = "[b]You:[/b] " + _escape(_last_question) + "\n\n[color=#f0786b]Guide unavailable: %s[/color]\n\n[color=#9cb0c6]The exhibit, the object and the lab still work. The scripted tour needs no model.[/color]" % _escape(message)


func show_tour_step(index: int, step: Dictionary, total: int) -> void:
	# The title is a plain Label and the caption is rich text; only the caption
	# needs escaping, or bracketed words would show as [lb].
	_tour_title.text = str(step.get("title", "Tour step"))
	_tour_caption.text = _escape(str(step.get("caption", "")))
	_tour_progress.text = "Step %d of %d. Captions are always shown." % [index + 1, total]


func set_play_state(playing: bool) -> void:
	if _tour_play != null:
		_tour_play.text = "Pause" if playing else "Play"


## Branch buttons for a tour stop that offers a choice. Each one jumps to the
## named step through the same tour_action path as Next and Back.
func show_choices(choices: Array) -> void:
	for child in _choices.get_children():
		child.queue_free()
	for choice in choices:
		var button := Button.new()
		button.text = str((choice as Dictionary).get("label", "Go"))
		# Packs name the branch target `goto_step_id`; `goto` is the older
		# spelling, kept so an imported pack written that way still works.
		var target := str((choice as Dictionary).get("goto_step_id", (choice as Dictionary).get("goto", "")))
		if target.is_empty():
			button.disabled = true
		else:
			button.pressed.connect(func() -> void: tour_action.emit("goto:" + target))
		_choices.add_child(button)


func set_paused(paused: bool) -> void:
	_resume.visible = paused
	if paused:
		_tour_progress.text = _tour_progress.text.split(" Ask")[0] + " Ask finished. Resume when you are ready."


## Compact pills for actions the guide took, so the learner can see what moved
## and why the screen changed.
func show_actions(pills: Array) -> void:
	if pills.is_empty():
		return
	var lines := PackedStringArray()
	for pill in pills:
		lines.append("[color=#78d9a6]▸ %s[/color]" % _escape(str(pill)))
	_transcript.text = _transcript.text + "\n\n" + "\n".join(lines)


## Shows what the local index found when no model is connected. Each row is a
## clickable chip that opens the record it came from.
func show_offline_results(question: String, results: Array) -> void:
	set_streaming(false)
	var lines := PackedStringArray()
	lines.append("[b]You:[/b] " + _escape(question))
	lines.append("")
	lines.append("[color=#9cb0c6]No model is connected, so this is a search of the loaded packs, not an answer.[/color]")
	if results.is_empty():
		lines.append("No record in the loaded packs mentions those words.")
	else:
		for result in results:
			var link := "retriever:%s:%s" % [str(result.get("kind", "")), str(result.get("id", ""))]
			lines.append("[url=%s]%s[/url] · %s" % [link, str(result.get("kind", "")), _escape(str(result.get("snippet", "")))])
	_transcript.text = "\n".join(lines)


func set_voice_state(mode_id: String, url: String, piper_binary: String, piper_model: String, description: String) -> void:
	for index in _voice_mode.item_count:
		if str(_voice_mode.get_item_metadata(index)) == mode_id:
			_voice_mode.select(index)
			break
	_voice_url.text = url
	_piper_binary.text = piper_binary
	_piper_model.text = piper_model
	_voice_status.text = description


func _emit_voice() -> void:
	voice_changed.emit(str(_voice_mode.get_item_metadata(_voice_mode.selected)), _voice_url.text,
		_piper_binary.text, _piper_model.text)


func set_speak_enabled(enabled: bool) -> void:
	_speak.set_pressed_no_signal(enabled)


func speak_enabled() -> bool:
	return _speak.button_pressed


func _escape(text: String) -> String:
	return text.replace("[", "[lb]")
