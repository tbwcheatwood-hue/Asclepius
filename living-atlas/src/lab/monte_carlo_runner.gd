class_name MonteCarloRunner
extends Node

## Runs a batch of seeds on the WorkerThreadPool.
##
## One task group, one task per seed. The main thread polls completion and
## reports progress, so the window keeps drawing while the sweep runs. Each
## worker writes only its own slot in a pre-sized array, and the done counter is
## guarded by a mutex, because Array writes are not atomic across threads.

signal progress_changed(fraction: float)
signal finished(result: Dictionary)

var _running := false
var _cancel := false
var _group := -1
var _mutex := Mutex.new()
var _results: Array = []
var _done := 0
var _total := 0
var _model_id := ""
var _params := {}
var _generations := 0
var _seeds: Array = []


func is_running() -> bool:
	return _running


func start(model_id: String, params: Dictionary, seed_list: Array, generations: int) -> bool:
	if _running or seed_list.is_empty():
		return false
	_seeds = seed_list.duplicate()
	_total = _seeds.size()
	_model_id = model_id
	_params = params.duplicate(true)
	_generations = generations
	_results.clear()
	_results.resize(_total)
	_done = 0
	_cancel = false
	_running = true
	_group = WorkerThreadPool.add_group_task(_run_seed, _total, -1, false, "living-atlas-monte-carlo")
	if _group < 0:
		_running = false
		finished.emit({"error": "could not start the worker pool task"})
		return false
	set_process(true)
	return true


func cancel() -> void:
	_cancel = true


func _run_seed(index: int) -> void:
	if _cancel:
		return
	var seed_value := int(_seeds[index])
	var result: Dictionary
	match _model_id:
		IteratedLearning.MODEL_ID:
			result = IteratedLearning.run(_params, seed_value, _generations)
		DiffusionModel.MODEL_ID:
			result = DiffusionModel.run(_params, seed_value, _generations)
		InnovationModel.MODEL_ID:
			result = InnovationModel.run(_params, seed_value, _generations)
		_:
			result = {"error": "unknown model id: %s" % _model_id}
	_mutex.lock()
	_results[index] = result
	_done += 1
	_mutex.unlock()


func _process(_delta: float) -> void:
	if not _running:
		return
	_mutex.lock()
	var done := _done
	_mutex.unlock()
	progress_changed.emit(float(done) / float(maxi(1, _total)))
	if _group >= 0 and WorkerThreadPool.is_group_task_completed(_group):
		WorkerThreadPool.wait_for_group_task_completion(_group)
		_group = -1
		_running = false
		set_process(false)
		_finish()


func _finish() -> void:
	progress_changed.emit(1.0)
	var collected: Array = []
	_mutex.lock()
	for result in _results:
		if result is Dictionary and not (result as Dictionary).is_empty():
			collected.append(result)
	_mutex.unlock()
	var summary := MonteCarlo.summarize(collected)
	finished.emit({
		"cancelled": _cancel,
		"runs": collected,
		"run_count": collected.size(),
		"summary": summary,
		"mean": MonteCarlo.mean_series(summary),
		"describe": MonteCarlo.describe(collected),
		"model_id": _model_id,
		"params": _params.duplicate(true),
		"seeds": _seeds.duplicate(),
		"generations": _generations,
	})
