class_name LabRunner
extends Node

## Runs a model off the main thread, reports progress, and can cancel.
##
## The models are pure data code, so nothing in the worker touches the scene
## tree. Results come back through call_deferred.

signal finished(result: Dictionary)
signal progress_changed(fraction: float)
signal cancelled

var _thread: Thread
var _cancel_flag := false
var _running := false
var _pending: Dictionary = {}


func is_running() -> bool:
	return _running


func start(model_id: String, params: Dictionary, seed_value: int, generations: int) -> bool:
	if _running:
		return false
	_running = true
	_cancel_flag = false
	_pending = {"model_id": model_id, "params": params.duplicate(true), "seed": seed_value, "generations": generations}
	_thread = Thread.new()
	var launch_error := _thread.start(_run_model)
	if launch_error != OK:
		_running = false
		finished.emit({"error": "could not start worker thread", "model_id": model_id})
		return false
	return true


func cancel() -> void:
	if _running:
		_cancel_flag = true
		cancelled.emit()


func _run_model() -> void:
	var model_id := str(_pending.get("model_id", ""))
	var params: Dictionary = _pending.get("params", {})
	var seed_value := int(_pending.get("seed", 1))
	var generations := int(_pending.get("generations", 50))
	var result: Dictionary
	match model_id:
		IteratedLearning.MODEL_ID:
			result = IteratedLearning.run(params, seed_value, generations, _report_progress, _is_cancelled)
		DiffusionModel.MODEL_ID:
			result = DiffusionModel.run(params, seed_value, generations, _report_progress, _is_cancelled)
		InnovationModel.MODEL_ID:
			result = InnovationModel.run(params, seed_value, generations, _report_progress, _is_cancelled)
		_:
			result = {"error": "unknown model id: %s" % model_id, "model_id": model_id}
	if not result.has("error") and not bool(result.get("cancelled", false)):
		# The comparison run and the metric definitions travel with the result,
		# so the main thread only draws them.
		result["baseline"] = LabBaseline.for_result(result)
		result["metric_definitions"] = _metric_definitions(model_id)
	_finish.call_deferred(result)


static func _metric_definitions(model_id: String) -> Dictionary:
	match model_id:
		IteratedLearning.MODEL_ID:
			return IteratedLearning.metric_definitions()
		DiffusionModel.MODEL_ID:
			return DiffusionModel.metric_definitions()
		InnovationModel.MODEL_ID:
			return InnovationModel.metric_definitions()
	return {}


func _report_progress(fraction: float) -> void:
	_emit_progress.call_deferred(fraction)


func _emit_progress(fraction: float) -> void:
	progress_changed.emit(fraction)


func _is_cancelled() -> bool:
	return _cancel_flag


func _finish(result: Dictionary) -> void:
	if _thread != null and _thread.is_started():
		_thread.wait_to_finish()
	_thread = null
	_running = false
	finished.emit(result)


func _notification(what: int) -> void:
	if what == NOTIFICATION_PREDELETE and _thread != null and _thread.is_started():
		_thread.wait_to_finish()
