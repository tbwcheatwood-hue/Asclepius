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
	"ocean_barrier": {"min": 0.0, "max": 1.0, "default": 0.4, "label": "Cost of crossing open water"},
}


static func default_params() -> Dictionary:
	var params := {}
	for key in PARAM_SPEC.keys():
		params[key] = PARAM_SPEC[key]["default"]
	return params


## What each chart line means in this model. The names are shared with the
## other models, but the measures are not the same thing.
static func metric_definitions() -> Dictionary:
	return {
		"expressivity": "share of people who hold any variant",
		"transmission_accuracy": "share of people who hold the most common variant",
		"structural_regularity": "1 minus the normalised entropy of the variant counts",
	}


## People need a position for the water barrier to mean anything. The model
## scatters them over the whole globe with the seed. This is a working
## assumption of the model, not a claim about where any population lived.
static func positions(nodes: int, seed_value: int) -> Array:
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_value ^ 0x5ea50
	var sites: Array = []
	for i in nodes:
		var z := rng.randf_range(-1.0, 1.0)
		var theta := rng.randf_range(0.0, TAU)
		var ring := sqrt(maxf(0.0, 1.0 - z * z))
		sites.append({
			"lat": rad_to_deg(asin(clampf(z, -1.0, 1.0))),
			"lon": rad_to_deg(atan2(ring * sin(theta), ring * cos(theta))),
		})
	return sites


## 1.0 means the contact passes freely, 0.0 means open water stops it. The
## midpoint of the pair decides: a crossing over land is never damped.
static func crossing_weight(a: Dictionary, b: Dictionary, grid: OceanCostGrid, barrier: float) -> float:
	if barrier <= 0.0 or grid == null or not grid.is_ready():
		return 1.0
	var lat_a := float(a.get("lat", 0.0))
	var lon_a := float(a.get("lon", 0.0))
	var lat_b := float(b.get("lat", 0.0))
	var lon_b := float(b.get("lon", 0.0))
	var mid_lat := (lat_a + lat_b) * 0.5
	var mid_lon := lon_a + AtlasMath.shortest_lon_delta(lon_a, lon_b) * 0.5
	var water := grid.value_at(mid_lat, mid_lon)
	return clampf(1.0 - clampf(barrier, 0.0, 1.0) * water, 0.0, 1.0)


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
	# A few long links, so the network is a ring with chords, not a plain ring.
	# They are fixed by the node count, so the same seed gives the same graph.
	var chords := maxi(1, nodes / 10)
	for i in chords:
		var a := (i * 7 + 3) % nodes
		var b := (i * 13 + 5) % nodes
		if a == b or adjacency[a].has(b):
			continue
		adjacency[a].append(b)
		adjacency[b].append(a)
	return adjacency


static func run(params: Dictionary, seed_value: int, steps: int, progress: Callable = Callable(), cancelled: Callable = Callable(), grid: OceanCostGrid = null) -> Dictionary:
	var nodes := clampi(int(params.get("nodes", 60)), 4, 400)
	var neighbours := clampi(int(params.get("neighbours", 4)), 2, 8)
	var copy_rate := clampf(float(params.get("copy_rate", 0.55)), 0.0, 1.0)
	var innovation := clampf(float(params.get("innovation", 0.05)), 0.0, 1.0)
	var barrier := clampf(float(params.get("ocean_barrier", 0.4)), 0.0, 1.0)
	var ocean_grid := grid if grid != null else OceanCostGrid.shared()
	var sites := positions(nodes, seed_value)
	var water_contacts := 0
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
				var weight := crossing_weight(sites[person], sites[teacher], ocean_grid, barrier)
				if weight < 1.0:
					water_contacts += 1
				if weight >= 1.0 or rng.randf() <= weight:
					variants[person] = variants[teacher]
		if progress.is_valid():
			progress.call(float(step) / float(total_steps))
	return {
		"cancelled": false,
		"model_id": MODEL_ID,
		"version": VERSION,
		"seed": seed_value,
		"params": {"nodes": nodes, "neighbours": neighbours, "copy_rate": copy_rate,
			"innovation": innovation, "ocean_barrier": barrier},
		"generations": total_steps,
		"series": series,
		"water_contacts": water_contacts,
		"grid_size": [ocean_grid.cols, ocean_grid.rows] if ocean_grid != null else [0, 0],
		"grid_ready": ocean_grid != null and ocean_grid.is_ready(),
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
