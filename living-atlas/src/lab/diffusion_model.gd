class_name DiffusionModel
extends RefCounted

## Model, not history.
##
## A trait spreads over a contact network. People copy a variant from someone
## they are connected to; sometimes they invent a new variant instead. Networks
## are made here, they are not evidence about who actually met whom.

const MODEL_ID := "contact_diffusion"
const VERSION := "1.0.0"
const PARAM_SPEC := {
	"nodes": {"min": 12, "max": 200, "default": 60, "label": "People in the network"},
	"neighbours": {"min": 2, "max": 8, "default": 4, "label": "Contacts per person"},
	"copy_rate": {"min": 0.0, "max": 1.0, "default": 0.55, "label": "Chance of copying a contact"},
	"innovation": {"min": 0.0, "max": 1.0, "default": 0.05, "label": "Chance of inventing a variant"},
}


static func default_params() -> Dictionary:
	var params := {}
	for key in PARAM_SPEC.keys():
		params[key] = PARAM_SPEC[key]["default"]
	return params


static func build_network(nodes: int, neighbours: int, seed_value: int) -> Array:
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_value
	var adjacency: Array = []
	for i in nodes:
		adjacency.append([])
	var half := maxi(1, neighbours / 2)
	for i in nodes:
		for step in range(1, half + 1):
			var other := (i + step) % nodes
			if other != i and not adjacency[i].has(other):
				adjacency[i].append(other)
				adjacency[other].append(i)
	return adjacency


static func run(params: Dictionary, seed_value: int, steps: int, progress: Callable = Callable(), cancelled: Callable = Callable()) -> Dictionary:
	var nodes := clampi(int(params.get("nodes", 60)), 4, 400)
	var neighbours := clampi(int(params.get("neighbours", 4)), 2, 8)
	var copy_rate := clampf(float(params.get("copy_rate", 0.55)), 0.0, 1.0)
	var innovation := clampf(float(params.get("innovation", 0.05)), 0.0, 1.0)
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_value
	var adjacency := build_network(nodes, neighbours, seed_value)
	var variants: Array = []
	variants.resize(nodes)
	for i in nodes:
		variants[i] = -1
	variants[0] = 0
	var next_variant := 1
	var series: Array = []
	var total_steps := maxi(1, steps)
	for step in range(0, total_steps + 1):
		if cancelled.is_valid() and bool(cancelled.call()):
			return {"cancelled": true, "series": series, "model_id": MODEL_ID, "version": VERSION}
		series.append(_measure(step, variants))
		if step == total_steps:
			break
		var person := rng.randi_range(0, nodes - 1)
		var contacts: Array = adjacency[person]
		if contacts.is_empty():
			continue
		if rng.randf() < innovation:
			variants[person] = next_variant
			next_variant += 1
		elif rng.randf() < copy_rate:
			var teacher: int = contacts[rng.randi_range(0, contacts.size() - 1)]
			if int(variants[teacher]) >= 0:
				variants[person] = variants[teacher]
		if progress.is_valid():
			progress.call(float(step) / float(total_steps))
	return {
		"cancelled": false,
		"model_id": MODEL_ID,
		"version": VERSION,
		"seed": seed_value,
		"params": {"nodes": nodes, "neighbours": neighbours, "copy_rate": copy_rate, "innovation": innovation},
		"generations": total_steps,
		"series": series,
	}


static func _measure(step: int, variants: Array) -> Dictionary:
	var counts := {}
	var adopted := 0
	for variant in variants:
		var key := int(variant)
		if key < 0:
			continue
		adopted += 1
		counts[key] = int(counts.get(key, 0)) + 1
	var total := maxi(1, variants.size())
	var majority := 0
	for key in counts.keys():
		majority = maxi(majority, int(counts[key]))
	var entropy := 0.0
	for key in counts.keys():
		var p := float(counts[key]) / float(maxi(1, adopted))
		entropy -= p * log(maxf(p, 1e-9))
	var max_entropy := log(maxf(2.0, float(counts.size())))
	return {
		"generation": step,
		"expressivity": clampf(float(adopted) / float(total), 0.0, 1.0),
		"transmission_accuracy": clampf(float(majority) / float(total), 0.0, 1.0),
		"structural_regularity": clampf(1.0 - entropy / max_entropy, 0.0, 1.0) if adopted > 1 else 0.0,
	}
