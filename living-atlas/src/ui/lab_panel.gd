class_name LabPanel
extends Control

## The lab: a model card, the parameters, a run, a comparison and an export.
## "Model, not history" is on the panel at all times, not only in the README.

signal run_requested(model_id: String, params: Dictionary, seed: int, generations: int)
signal sweep_requested(model_id: String, params: Dictionary, seeds: int, generations: int)
signal cancel_requested()
signal close_requested()
signal export_requested(result: Dictionary)
signal export_png_requested()
signal preset_selected(preset_id: String)
signal tour_requested()

const MODELS := [
	{"id": "iterated_learning", "label": "Iterated learning (Kirby, Cornish & Smith 2008)"},
	{"id": "contact_diffusion", "label": "Contact diffusion over a network"},
	{"id": "cumulative_innovation", "label": "Cumulative innovation"},
]

const DEFINITIONS := """Expressivity: the share of meanings that have their own signal. 1.0 means every meaning is distinct.
Transmission accuracy: the share of meanings whose signal survived unchanged from the previous generation.
Structural regularity: how consistently the same part of a signal goes with the same meaning feature. 1.0 means fully systematic."""

const ASSUMPTIONS := """What this model assumes: a fixed set of invented meanings, a learner who sees only part of the language, and a stated chance of regularizing. When a meaning feature was never shown, the learner keeps the model's form for it; without that assumption structure would not build up. This is a choice of this implementation. It omits real speakers, real words, borrowing, population change and history. Different parameters give different plausible outcomes. None of them is a record of what happened."""

var _model_select: OptionButton
var _sliders := {}
var _slider_values := {}
var _seed: SpinBox
var _generations: SpinBox
var _run_button: Button
var _cancel_button: Button
var _compare: CheckButton
var _status: Label
var _progress: ProgressBar
var _graph: MetricGraph
var _metric_card: RichTextLabel
var _model_note: Label
var _params_box: VBoxContainer
var _version_label: Label
var _result: Dictionary = {}
var _baseline: Dictionary = {}
var _busy := false
var _seeds: SpinBox
var _sweep_button: Button
var _preset_select: OptionButton
var _sweep_summary: Dictionary = {}


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	_build()
	_apply_model(_model_select.selected)


func _build() -> void:
	var shade := ColorRect.new()
	shade.color = Color(0.02, 0.026, 0.036, 0.72)
	shade.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	shade.offset_top = 74
	shade.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(shade)

	var root := HBoxContainer.new()
	root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	root.offset_left = 28.0
	root.offset_right = -28.0
	root.offset_top = 84.0
	root.offset_bottom = -24.0
	root.add_theme_constant_override("separation", 18)
	add_child(root)

	var left := PanelContainer.new()
	left.custom_minimum_size = Vector2(420, 0)
	root.add_child(left)
	var left_scroll := ScrollContainer.new()
	left_scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	left.add_child(left_scroll)
	var column := VBoxContainer.new()
	column.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	column.add_theme_constant_override("separation", 10)
	left_scroll.add_child(column)

	column.add_child(AppTheme.badge("Model, not history", AppTheme.VIOLET))
	column.add_child(AppTheme.heading("Cultural evolution lab", 19))
	column.add_child(AppTheme.caption("Change one variable, keep the seed, and rerun. Same seed and same parameters give the same run."))

	_model_select = OptionButton.new()
	for model in MODELS:
		_model_select.add_item(str(model["label"]))
	_model_select.item_selected.connect(_apply_model)
	column.add_child(_model_select)

	_preset_select = OptionButton.new()
	_preset_select.add_item("Load a preset from the active packs")
	_preset_select.item_selected.connect(func(index: int) -> void:
		if index > 0:
			preset_selected.emit(str(_preset_select.get_item_metadata(index))))
	column.add_child(_preset_select)
	_model_note = AppTheme.caption("")
	column.add_child(_model_note)

	_params_box = VBoxContainer.new()
	_params_box.add_theme_constant_override("separation", 4)
	column.add_child(_params_box)

	var seed_row := HBoxContainer.new()
	seed_row.add_theme_constant_override("separation", 8)
	var seed_label := Label.new()
	seed_label.text = "Seed"
	seed_row.add_child(seed_label)
	_seed = SpinBox.new()
	_seed.min_value = 1
	_seed.max_value = 999999
	_seed.value = 7
	seed_row.add_child(_seed)
	var gen_label := Label.new()
	gen_label.text = "Generations"
	seed_row.add_child(gen_label)
	_generations = SpinBox.new()
	_generations.min_value = 1
	_generations.max_value = 2000
	_generations.value = 40
	seed_row.add_child(_generations)
	column.add_child(seed_row)

	_compare = CheckButton.new()
	_compare.text = "Compare with a baseline (same seed)"
	_compare.button_pressed = true
	column.add_child(_compare)

	var sweep_row := HBoxContainer.new()
	sweep_row.add_theme_constant_override("separation", 8)
	var sweep_label := Label.new()
	sweep_label.text = "Seeds in a sweep"
	sweep_row.add_child(sweep_label)
	_seeds = SpinBox.new()
	_seeds.min_value = 2
	_seeds.max_value = 100
	_seeds.value = 12
	sweep_row.add_child(_seeds)
	_sweep_button = Button.new()
	_sweep_button.text = "Sweep seeds"
	_sweep_button.tooltip_text = "Run the model once per seed on the worker pool and draw the spread"
	_sweep_button.pressed.connect(func() -> void: _on_sweep())
	sweep_row.add_child(_sweep_button)
	column.add_child(sweep_row)

	var buttons := HBoxContainer.new()
	buttons.add_theme_constant_override("separation", 8)
	_run_button = Button.new()
	_run_button.text = "Run"
	_run_button.pressed.connect(_on_run)
	buttons.add_child(_run_button)
	_cancel_button = Button.new()
	_cancel_button.text = "Cancel"
	_cancel_button.disabled = true
	_cancel_button.pressed.connect(func() -> void: cancel_requested.emit())
	buttons.add_child(_cancel_button)
	var reset := Button.new()
	reset.text = "Reset"
	reset.pressed.connect(func() -> void:
		_seed.value = 7
		_generations.value = 40
		_apply_model(_model_select.selected))
	buttons.add_child(reset)
	column.add_child(buttons)

	var export_row := HBoxContainer.new()
	export_row.add_theme_constant_override("separation", 8)
	var export_button := Button.new()
	export_button.text = "Export CSV + JSON"
	export_button.pressed.connect(func() -> void:
		if not _result.is_empty():
			export_requested.emit(_result))
	export_row.add_child(export_button)
	var png_button := Button.new()
	png_button.text = "Export chart PNG"
	png_button.pressed.connect(func() -> void: export_png_requested.emit())
	export_row.add_child(png_button)
	var back := Button.new()
	back.text = "Back to exhibit"
	back.pressed.connect(func() -> void: close_requested.emit())
	export_row.add_child(back)
	column.add_child(export_row)

	_progress = ProgressBar.new()
	_progress.min_value = 0.0
	_progress.max_value = 1.0
	_progress.value = 0.0
	_progress.show_percentage = false
	_progress.custom_minimum_size = Vector2(0, 6)
	column.add_child(_progress)

	_status = AppTheme.caption("Ready.")
	column.add_child(_status)
	_version_label = AppTheme.caption("")
	column.add_child(_version_label)

	column.add_child(AppTheme.divider())
	column.add_child(AppTheme.heading("What the metrics mean", 14))
	column.add_child(AppTheme.caption(DEFINITIONS))
	column.add_child(AppTheme.divider())
	column.add_child(AppTheme.heading("Assumptions", 14))
	column.add_child(AppTheme.caption(ASSUMPTIONS))

	var right := PanelContainer.new()
	right.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	root.add_child(right)
	var right_column := VBoxContainer.new()
	right_column.add_theme_constant_override("separation", 10)
	right.add_child(right_column)
	right_column.add_child(AppTheme.heading("Results", 17))
	_graph = MetricGraph.new()
	_graph.size_flags_vertical = Control.SIZE_EXPAND_FILL
	right_column.add_child(_graph)
	_metric_card = RichTextLabel.new()
	_metric_card.bbcode_enabled = true
	_metric_card.fit_content = true
	_metric_card.scroll_active = false
	_metric_card.custom_minimum_size = Vector2(0, 110)
	_metric_card.text = "[color=#9cb0c6]Faint lines are the baseline run: full bottleneck, no copying error, no pressure.[/color]"
	right_column.add_child(_metric_card)


func _apply_model(index: int) -> void:
	var model_id := str(MODELS[index]["id"])
	for child in _params_box.get_children():
		_params_box.remove_child(child)
		child.queue_free()
	_sliders.clear()
	_slider_values.clear()

	var spec := _spec_for(model_id)
	for key in spec.keys():
		var info: Dictionary = spec[key]
		var row := VBoxContainer.new()
		var label_row := HBoxContainer.new()
		var label := Label.new()
		label.text = str(info.get("label", key))
		label.add_theme_font_size_override("font_size", 12)
		label_row.add_child(label)
		var spacer := Control.new()
		spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
		label_row.add_child(spacer)
		var value_label := Label.new()
		value_label.add_theme_font_size_override("font_size", 12)
		value_label.add_theme_color_override("font_color", AppTheme.ACCENT)
		value_label.text = str(info.get("default", 0))
		label_row.add_child(value_label)
		row.add_child(label_row)
		var default_value := float(info.get("default", 0))
		var is_integer := absf(default_value - round(default_value)) < 0.0001 and default_value >= 4.0
		var slider := HSlider.new()
		slider.min_value = float(info.get("min", 0))
		slider.max_value = float(info.get("max", 1))
		slider.step = 1.0 if is_integer else 0.01
		slider.value = default_value
		slider.focus_mode = Control.FOCUS_ALL
		slider.value_changed.connect(func(value: float) -> void:
			_slider_values[key] = value
			value_label.text = _format_value(value, slider.step)
			_update_status_preview())
		_slider_values[key] = default_value
		_sliders[key] = slider
		row.add_child(slider)
		_params_box.add_child(row)

	var note := ""
	match model_id:
		"iterated_learning":
			note = "Twelve invented meanings: three shapes times four motions. A learner sees a bottleneck of meanings, then becomes the teacher."
			_generations.max_value = 400
			_generations.value = 40
		"contact_diffusion":
			note = "A ring network with a few extra links. One person starts with a variant."
			_generations.max_value = 4000
			_generations.value = 600
		"cumulative_innovation":
			note = "Each generation copies a toolkit and may add one element."
			_generations.max_value = 2000
			_generations.value = 120
	var definitions := _definitions_for(model_id)
	if not definitions.is_empty():
		var lines := PackedStringArray()
		for key in definitions.keys():
			lines.append("%s: %s" % [str(key).replace("_", " "), str(definitions[key])])
		note += "\nMetrics — " + "; ".join(lines) + "."
	_model_note.text = note
	_status.text = "Ready. Model version %s." % _version_for(model_id)
	_version_label.text = "Model id: %s  ·  version %s" % [model_id, _version_for(model_id)]


func _spec_for(model_id: String) -> Dictionary:
	match model_id:
		"iterated_learning":
			return IteratedLearning.PARAM_SPEC
		"contact_diffusion":
			return DiffusionModel.PARAM_SPEC
		"cumulative_innovation":
			return InnovationModel.PARAM_SPEC
	return {}


## The chart names are shared between models, so the panel says what each one
## measures for the model that is selected.
func _definitions_for(model_id: String) -> Dictionary:
	match model_id:
		"iterated_learning":
			return IteratedLearning.metric_definitions()
		"contact_diffusion":
			return DiffusionModel.metric_definitions()
		"cumulative_innovation":
			return InnovationModel.metric_definitions()
	return {}


func _version_for(model_id: String) -> String:
	match model_id:
		"iterated_learning":
			return IteratedLearning.VERSION
		"contact_diffusion":
			return DiffusionModel.VERSION
		"cumulative_innovation":
			return InnovationModel.VERSION
	return "?"


func _format_value(value: float, step: float) -> String:
	return str(int(round(value))) if step >= 0.5 else "%.2f" % value


func _update_status_preview() -> void:
	_status.text = "Parameters changed. Press Run to apply them."


func _on_run() -> void:
	var model_id := str(MODELS[_model_select.selected]["id"])
	set_busy(true)
	run_requested.emit(model_id, current_params(), int(_seed.value), int(_generations.value))


func current_params() -> Dictionary:
	var params := {}
	for key in _slider_values.keys():
		params[key] = _slider_values[key]
	return params


func _on_sweep() -> void:
	set_busy(true)
	sweep_requested.emit(current_model_id(), current_params(), int(_seeds.value), int(_generations.value))


## Presets from the active packs, labelled with the model they drive.
func set_presets(entries: Array) -> void:
	if _preset_select == null:
		return
	_preset_select.clear()
	_preset_select.add_item("Load a preset from the active packs")
	for entry in entries:
		_preset_select.add_item("%s (%s)" % [str(entry.get("label", "")), str(entry.get("model_id", ""))])
		_preset_select.set_item_metadata(_preset_select.item_count - 1, str(entry.get("id", "")))


func show_sweep(result: Dictionary) -> void:
	_sweep_summary = result
	set_busy(false)
	var summary: Array = result.get("summary", [])
	if bool(result.get("cancelled", false)):
		_status.text = "Sweep cancelled after %d run(s)." % int(result.get("run_count", 0))
		set_busy(false)
		if not summary.is_empty():
			_graph.show_sweep(summary)
		return
	_graph.show_sweep(summary)
	var described: Dictionary = result.get("describe", {})
	var final: Dictionary = described.get("final", {})
	var lines := PackedStringArray()
	lines.append("[b]Sweep of %d seeds, %d generation(s)[/b]" % [int(result.get("run_count", 0)), int(result.get("generations", 0))])
	lines.append("Lines are means. Faint lines are the min and max across seeds.")
	lines.append("[color=#73b8fa]expressivity[/color]  %.2f (range %.2f-%.2f)" % [
		float(final.get("expressivity_mean", 0.0)), float(final.get("expressivity_min", 0.0)), float(final.get("expressivity_max", 0.0))])
	lines.append("[color=#f9c759]transmission accuracy[/color]  %.2f (range %.2f-%.2f)" % [
		float(final.get("transmission_accuracy_mean", 0.0)), float(final.get("transmission_accuracy_min", 0.0)), float(final.get("transmission_accuracy_max", 0.0))])
	lines.append("[color=#78d9a6]structural regularity[/color]  %.2f (range %.2f-%.2f)" % [
		float(final.get("structural_regularity_mean", 0.0)), float(final.get("structural_regularity_min", 0.0)), float(final.get("structural_regularity_max", 0.0))])
	lines.append("[color=#9cb0c6]The range is the spread over seeds, not a confidence interval.[/color]")
	_metric_card.text = "\n".join(lines)
	_status.text = "Sweep finished: %d runs on the worker pool." % int(result.get("run_count", 0))


func last_sweep() -> Dictionary:
	return _sweep_summary


func graph_rect() -> Rect2:
	return _graph.get_global_rect()


func set_busy(busy: bool) -> void:
	_busy = busy
	_run_button.disabled = busy
	_sweep_button.disabled = busy
	_cancel_button.disabled = not busy
	if not busy:
		_progress.value = 0.0


func set_progress(fraction: float) -> void:
	_progress.value = clampf(fraction, 0.0, 1.0)


func set_status(text: String) -> void:
	_status.text = text


func show_result(result: Dictionary) -> void:
	_result = result
	if result.has("error"):
		set_busy(false)
		_status.text = "Run failed: " + str(result["error"])
		return
	if bool(result.get("cancelled", false)):
		set_busy(false)
		_status.text = "Run cancelled. The series below stopped where it stopped."
		_graph.show_run(result.get("series", []))
		return
	set_busy(false)
	_status.text = "Finished %d generations with seed %d." % [int(result.get("generations", 0)), int(result.get("seed", 0))]
	_graph.show_run(result.get("series", []), _baseline.get("series", []))
	_show_metric_summary(result)


func show_baseline(result: Dictionary) -> void:
	_baseline = result
	if not _result.is_empty():
		_graph.show_run(_result.get("series", []), _baseline.get("series", []))


func _show_metric_summary(result: Dictionary) -> void:
	var series: Array = result.get("series", [])
	if series.is_empty():
		return
	var last: Dictionary = series[series.size() - 1]
	var lines := PackedStringArray()
	lines.append("[b]Final generation[/b]")
	lines.append("[color=#73b8fa]expressivity[/color]  %.2f" % float(last.get("expressivity", 0.0)))
	lines.append("[color=#f9c759]transmission accuracy[/color]  %.2f" % float(last.get("transmission_accuracy", 0.0)))
	lines.append("[color=#78d9a6]structural regularity[/color]  %.2f" % float(last.get("structural_regularity", 0.0)))
	if not _baseline.is_empty():
		var base_series: Array = _baseline.get("series", [])
		if not base_series.is_empty():
			var base_last: Dictionary = base_series[base_series.size() - 1]
			lines.append("")
			lines.append("[color=#9cb0c6]baseline regularity %.2f, accuracy %.2f[/color]" % [
				float(base_last.get("structural_regularity", 0.0)), float(base_last.get("transmission_accuracy", 0.0))])
	lines.append("")
	lines.append("[color=#9cb0c6]Seed %d, model %s v%s. A different seed gives a different run.[/color]" % [
		int(result.get("seed", 0)), str(result.get("model_id", "")), str(result.get("version", ""))])
	_metric_card.text = "\n".join(lines)


func current_model_id() -> String:
	return str(MODELS[_model_select.selected]["id"])


func current_seed() -> int:
	return int(_seed.value)


func current_generations() -> int:
	return int(_generations.value)


func compare_enabled() -> bool:
	return _compare.button_pressed
