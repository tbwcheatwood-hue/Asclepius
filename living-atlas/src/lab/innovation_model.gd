class_name InnovationModel
extends RefCounted

## Model, not history.
##
## Cumulative innovation: each generation copies a toolkit from a model and
## loses some of it with imperfect transmission, and may add one new element.
## Bigger, better-connected populations keep more. This is a demonstration of
## the proposed mechanism, not a measurement of any real toolkit.

const MODEL_ID := "cumulative_innovation"
const VERSION := "1.0.0"
const PARAM_SPEC := {
	"population": {"min": 2, "max": 200, "default": 40, "label": "Population size"},
	"fidelity": {"min": 0.1, "max": 1.0, "default": 0.85, "label": "Transmission fidelity"},
	"innovation_rate": {"min": 0.0, "max": 1.0, "default": 0.08, "label": "Chance of a new element"},
	"generations": {"min": 1, "max": 400, "default": 120, "label": "Generations"},
}


static func default_params() -> Dictionary:
	var params := {}
	for key in PARAM_SPEC.keys():
		params[key] = PARAM_SPEC[key]["default"]
	return params


static func metric_definitions() -> Dictionary:
	return {
		"expressivity": "mean toolkit size divided by 40 elements",
		"transmission_accuracy": "mean toolkit size divided by the largest toolkit",
		"structural_regularity": "distinct elements in the population divided by 60",
	}


static func run(params: Dictionary, seed_value: int, steps: int, progress: Callable = Callable(), cancelled: Callable = Callable()) -> Dictionary:
	var population := clampi(int(params.get("population", 40)), 2, 400)
	var fidelity := clampf(float(params.get("fidelity", 0.85)), 0.0, 1.0)
	var innovation_rate := clampf(float(params.get("innovation_rate", 0.08)), 0.0, 1.0)
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_value
	var toolkits: Array = []
	for i in population:
		toolkits.append([0])
	var next_element := 1
	var series: Array = []
	var total_steps := maxi(1, steps)
	for step in range(0, total_steps + 1):
		if cancelled.is_valid() and bool(cancelled.call()):
			return {"cancelled": true, "series": series, "model_id": MODEL_ID, "version": VERSION}
		series.append(_measure(step, toolkits))
		if step == total_steps:
			break
		var learner := rng.randi_range(0, population - 1)
		var teacher := rng.randi_range(0, population - 1)
		var source: Array = toolkits[teacher]
		var copied: Array = []
		for element in source:
			if rng.randf() < fidelity:
				copied.append(element)
		if rng.randf() < innovation_rate:
			copied.append(next_element)
			next_element += 1
		toolkits[learner] = copied
		if progress.is_valid():
			progress.call(float(step) / float(total_steps))
	var max_size := 0
	var mean_size := 0.0
	for toolkit in toolkits:
		max_size = maxi(max_size, toolkit.size())
		mean_size += float(toolkit.size())
	return {
		"cancelled": false,
		"model_id": MODEL_ID,
		"version": VERSION,
		"seed": seed_value,
		"params": {"population": population, "fidelity": fidelity, "innovation_rate": innovation_rate},
		"generations": total_steps,
		"series": series,
		"final_mean_toolkit": mean_size / float(population),
		"final_max_toolkit": max_size,
	}


static func _measure(step: int, toolkits: Array) -> Dictionary:
	var mean := 0.0
	var largest := 0
	var all_elements := {}
	for toolkit in toolkits:
		mean += float(toolkit.size())
		largest = maxi(largest, toolkit.size())
		for element in toolkit:
			all_elements[int(element)] = true
	var population := maxi(1, toolkits.size())
	var mean_size := mean / float(population)
	return {
		"generation": step,
		"expressivity": clampf(mean_size / 40.0, 0.0, 1.0),
		"transmission_accuracy": clampf(mean_size / maxf(1.0, float(largest)), 0.0, 1.0),
		"structural_regularity": clampf(float(all_elements.size()) / 60.0, 0.0, 1.0),
	}
