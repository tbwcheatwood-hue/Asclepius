class_name LabController
extends Node

## Owns the lab route: the model run, its baseline companion, the exports and
## the "simulate this" presets that come from exhibit packs.
##
## The models are pure data code, so the worker thread touches nothing in the
## scene tree. Every export records the model id, version, seed and parameters.

signal status_changed(text: String)
signal route_requested(route_id: String)
signal result_ready(result: Dictionary)

var db: ContentDB
var state: AppState
var panel: LabPanel
var runner: LabRunner

var _last_result: Dictionary = {}
var _last_baseline: Dictionary = {}
var _pending_preset := ""
var monte := MonteCarloRunner.new()


func setup(content: ContentDB, app_state: AppState, lab_panel: LabPanel, lab_runner: LabRunner) -> void:
	db = content
	state = app_state
	panel = lab_panel
	runner = lab_runner
	monte.name = "MonteCarloRunner"
	add_child(monte)
	_wire()
	refresh_presets()


func _wire() -> void:
	panel.run_requested.connect(start_run)
	panel.cancel_requested.connect(func() -> void: runner.cancel())
	panel.close_requested.connect(func() -> void: route_requested.emit("globe"))
	panel.export_requested.connect(export_run)
	panel.export_png_requested.connect(export_png)
	panel.sweep_requested.connect(start_sweep)
	panel.preset_selected.connect(func(preset_id: String) -> void: apply_preset(preset_id))
	monte.progress_changed.connect(panel.set_progress)
	monte.finished.connect(_on_sweep_finished)
	runner.progress_changed.connect(panel.set_progress)
	runner.cancelled.connect(func() -> void: panel.set_status("Cancelling after the current generation..."))
	runner.finished.connect(_on_finished)


func start_run(model_id: String, params: Dictionary, seed_value: int, generations: int) -> void:
	if runner.is_running():
		panel.set_status("A run is already going. Cancel it first.")
		return
	panel.set_busy(true)
	panel.set_status("Running %s with seed %d..." % [model_id, seed_value])
	state.set_lab({"model_id": model_id, "params": params.duplicate(true), "seed": seed_value,
		"generations": generations, "running": true})
	var started := runner.start(model_id, params, seed_value, generations)
	if not started:
		panel.set_busy(false)
		panel.set_status("The worker thread could not start.")


func _on_finished(result: Dictionary) -> void:
	panel.set_busy(false)
	_last_result = result
	if result.has("error"):
		panel.show_result(result)
		status_changed.emit("Run failed: %s" % str(result.get("error", "")))
		return
	if bool(result.get("cancelled", false)):
		panel.show_result(result)
		status_changed.emit("Run cancelled at generation %d." % int(((result.get("series", []) as Array).size())))
		return
	panel.show_result(result)
	_last_baseline = _baseline_for(result)
	if not _last_baseline.is_empty() and panel.compare_enabled():
		panel.show_baseline(_last_baseline)
	state.set_lab({"model_id": str(result.get("model_id", "")), "params": result.get("params", {}),
		"seed": int(result.get("seed", 0)), "generations": int(result.get("generations", 0)),
		"running": false, "last_generation": _final_generation(result)})
	result_ready.emit(result)
	status_changed.emit("Finished %d generations with seed %d." % [
		int(result.get("generations", 0)), int(result.get("seed", 0))])


func _final_generation(result: Dictionary) -> Dictionary:
	var series: Array = result.get("series", [])
	return series[series.size() - 1] if not series.is_empty() else {}


## A fixed-parameter comparison run for the same seed, so the learner can see
## what the parameters did.
func _baseline_for(result: Dictionary) -> Dictionary:
	var seed_value := int(result.get("seed", 1))
	var generations := int(result.get("generations", 40))
	match str(result.get("model_id", "")):
		IteratedLearning.MODEL_ID:
			return IteratedLearning.baseline(seed_value, generations)
		DiffusionModel.MODEL_ID:
			return DiffusionModel.run({"nodes": 60, "neighbours": 4, "copy_rate": 1.0, "innovation": 0.0},
				seed_value, generations)
		InnovationModel.MODEL_ID:
			return InnovationModel.run({"population": 200, "fidelity": 1.0, "innovation_rate": 0.02},
				seed_value, generations)
	return {}


func preset_ids() -> Array:
	return db.preset_ids()


## The preset list follows the active packs, so importing a pack adds its
## presets without a restart.
func refresh_presets() -> void:
	var entries: Array = []
	for preset_id in db.preset_ids():
		var preset := db.get_lab_preset(str(preset_id))
		entries.append({
			"id": str(preset_id),
			"label": str(preset.get("label", preset_id)),
			"model_id": str(preset.get("model_id", "")),
		})
	panel.set_presets(entries)


func start_sweep(model_id: String, params: Dictionary, seeds: int, generations: int) -> void:
	if monte.is_running() or runner.is_running():
		panel.set_status("A run is already going. Cancel it first.")
		return
	var seed_list := MonteCarlo.seeds(seeds, 0)
	panel.set_busy(true)
	panel.set_status("Sweeping %d seeds of %s..." % [seed_list.size(), model_id])
	if not monte.start(model_id, params, seed_list, generations):
		panel.set_busy(false)
		panel.set_status("The worker pool could not start the sweep.")


func _on_sweep_finished(result: Dictionary) -> void:
	if result.has("error"):
		panel.set_busy(false)
		panel.set_status("Sweep failed: %s" % str(result.get("error", "")))
		return
	panel.show_sweep(result)
	state.set_lab({"sweep_seeds": int(result.get("run_count", 0)), "model_id": str(result.get("model_id", "")),
		"params": result.get("params", {}), "running": false})
	status_changed.emit("Sweep finished: %d runs." % int(result.get("run_count", 0)))


## Captures the chart area of this window as a PNG. It is the graph as drawn,
## not a re-render, so what is exported is what was on screen.
func export_png() -> void:
	var rect := panel.graph_rect()
	if rect.size.x < 4.0 or rect.size.y < 4.0:
		panel.set_status("There is no chart area to capture yet.")
		return
	await RenderingServer.frame_post_draw
	var image := get_viewport().get_texture().get_image()
	var bounds := Rect2i(Vector2i(rect.position), Vector2i(rect.size)).intersection(Rect2i(Vector2i.ZERO, image.get_size()))
	if bounds.size.x < 4 or bounds.size.y < 4:
		panel.set_status("The chart area is outside the window.")
		return
	var cropped := image.get_region(bounds)
	DirAccess.make_dir_recursive_absolute("user://exports")
	var stamp := Time.get_datetime_string_from_system(true).replace(":", "").replace("-", "").replace("T", "_")
	var path := "user://exports/chart_%s.png" % stamp
	var error := cropped.save_png(path)
	if error == OK:
		panel.set_status("Chart saved to %s" % ProjectSettings.globalize_path(path))
	else:
		panel.set_status("Chart export failed: %s" % error_string(error))


## "Simulate this": run a preset from the active packs. Returns false and says
## why when the id is unknown or the params do not fit the model.
func apply_preset(preset_id: String) -> bool:
	var preset := db.get_lab_preset(preset_id)
	if preset.is_empty():
		panel.set_status("No lab preset with id %s in the active packs." % preset_id)
		return false
	if runner.is_running():
		panel.set_status("A run is already going. Cancel it first.")
		return false
	var model_id := str(preset.get("model_id", ""))
	var params: Dictionary = preset.get("params", {})
	var seeds := maxi(1, int(preset.get("seeds", 1)))
	_pending_preset = preset_id
	panel.set_status("Preset: %s (%s, %d seed(s)). %s" % [
		str(preset.get("label", preset_id)), model_id, seeds, str(preset.get("note", ""))])
	var generations := panel.current_generations()
	start_run(model_id, params, 1, generations)
	state.set_lab({"last_preset": preset_id})
	return true


func export_run(result: Dictionary) -> void:
	if result.is_empty():
		panel.set_status("There is no finished run to export.")
		return
	var directory := "user://exports"
	DirAccess.make_dir_recursive_absolute(directory)
	var stamp := Time.get_datetime_string_from_system(true).replace(":", "").replace("-", "").replace("T", "_")
	var base := "%s_seed%d_%s" % [str(result.get("model_id", "run")), int(result.get("seed", 0)), stamp]

	var csv_path := directory.path_join(base + ".csv")
	var csv_error := LabCSV.write_file(csv_path, result)
	var json_path := directory.path_join(base + ".json")
	var json_error := LabCSV.write_json(json_path, result)

	if csv_error == OK and json_error == OK:
		panel.set_status("Exported %s and %s" % [
			ProjectSettings.globalize_path(csv_path), ProjectSettings.globalize_path(json_path)])
	else:
		panel.set_status("Export failed: %s" % error_string(csv_error if csv_error != OK else json_error))
	status_changed.emit("Export written to %s" % ProjectSettings.globalize_path(directory))


func last_result() -> Dictionary:
	return _last_result


func last_baseline() -> Dictionary:
	return _last_baseline
