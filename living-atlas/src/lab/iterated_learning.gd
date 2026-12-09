class_name IteratedLearning
extends RefCounted

## Model, not history.
##
## An iterated-learning chain in the sense of Kirby, Cornish & Smith (2008):
## one learner's language becomes the next learner's input. This is a small
## implementation of the mechanism they describe, not a re-run of their
## experiment. Twelve invented meanings combine one of three shapes with one of
## four motions. Signals are built from syllables.
##
## Parameters
##   bottleneck  how many of the 12 meanings the next learner sees per generation
##   copy_error  chance that each character of an observed signal is copied wrong
##   pressure    chance that a learner regularizes what it saw into a systematic
##               shape+motion grammar instead of memorizing the examples

const MODEL_ID := "iterated_learning"
const VERSION := "1.0.0"
const SHAPES := ["round", "long", "flat"]
const MOTIONS := ["still", "rise", "fall", "spiral"]
const SYLLABLES := ["ka", "mi", "tu", "ne", "po", "ra", "si", "vo", "le", "du", "ga", "zi"]
const PARAM_SPEC := {
	"bottleneck": {"min": 1, "max": 12, "default": 5, "label": "Transmission bottleneck (meanings shown)"},
	"copy_error": {"min": 0.0, "max": 0.6, "default": 0.1, "label": "Copying error (per character)"},
	"pressure": {"min": 0.0, "max": 1.0, "default": 0.8, "label": "Pressure to keep distinctions apart"},
}


static func default_params() -> Dictionary:
	var params := {}
	for key in PARAM_SPEC.keys():
		params[key] = PARAM_SPEC[key]["default"]
	return params


static func metric_definitions() -> Dictionary:
	return {
		"expressivity": "share of the 12 meanings with a distinct signal",
		"transmission_accuracy": "share of meanings copied unchanged from the previous generation",
		"structural_regularity": "how consistently one shape shares a syllable and one motion shares a syllable",
	}


static func meanings() -> Array:
	var list: Array = []
	for shape in SHAPES.size():
		for motion in MOTIONS.size():
			list.append({
				"id": "%s_%s" % [SHAPES[shape], MOTIONS[motion]],
				"shape": SHAPES[shape],
				"motion": MOTIONS[motion],
			})
	return list


static func run(params: Dictionary, seed_value: int, generations: int, progress: Callable = Callable(), cancelled: Callable = Callable()) -> Dictionary:
	var bottleneck := clampi(int(params.get("bottleneck", 5)), 1, 12)
	var copy_error := clampf(float(params.get("copy_error", 0.1)), 0.0, 1.0)
	var pressure := clampf(float(params.get("pressure", 0.8)), 0.0, 1.0)
	var steps := maxi(0, generations)
	var rng := RandomNumberGenerator.new()
	rng.seed = seed_value

	var all_meanings := meanings()
	var language := {}
	for meaning in all_meanings:
		language[meaning["id"]] = _random_signal(rng)

	var series: Array = []
	series.append(_measure(0, language, language, all_meanings))
	for generation in range(1, steps + 1):
		if cancelled.is_valid() and bool(cancelled.call()):
			return {"cancelled": true, "series": series, "model_id": MODEL_ID, "version": VERSION}
		var observed := _sample(all_meanings, bottleneck, rng)
		var data: Array = []
		for meaning in observed:
			data.append({"meaning": meaning, "signal": _corrupt(language[meaning["id"]], copy_error, rng)})
		var next_language := _learn(pressure, data, all_meanings, rng, language)
		series.append(_measure(generation, next_language, language, all_meanings))
		language = next_language
		if progress.is_valid():
			progress.call(float(generation) / float(maxi(1, steps)))
	return {
		"cancelled": false,
		"model_id": MODEL_ID,
		"version": VERSION,
		"seed": seed_value,
		"params": {"bottleneck": bottleneck, "copy_error": copy_error, "pressure": pressure},
		"generations": steps,
		"series": series,
	}


static func _random_signal(rng: RandomNumberGenerator) -> String:
	var first: String = SYLLABLES[rng.randi_range(0, SYLLABLES.size() - 1)]
	var second: String = SYLLABLES[rng.randi_range(0, SYLLABLES.size() - 1)]
	return first + second


static func _sample(all_meanings: Array, count: int, rng: RandomNumberGenerator) -> Array:
	var pool := all_meanings.duplicate()
	var picked: Array = []
	for i in mini(count, pool.size()):
		var index := rng.randi_range(0, pool.size() - 1)
		picked.append(pool[index])
		pool.remove_at(index)
	return picked


static func _corrupt(form: String, copy_error: float, rng: RandomNumberGenerator) -> String:
	if copy_error <= 0.0:
		return form
	var out := ""
	for i in form.length():
		var ch := form[i]
		if rng.randf() < copy_error:
			ch = String.chr(rng.randi_range(97, 122))
		out += ch
	return out


## A learner that regularizes builds a shape syllable and a motion syllable from
## the most common evidence, and invents one where it saw nothing. A learner
## that does not regularize keeps the literal examples and improvises the rest.
static func _learn(pressure: float, data: Array, all_meanings: Array, rng: RandomNumberGenerator, teacher: Dictionary) -> Dictionary:
	# Literal language: copy what was heard, improvise the rest.
	var literal := {}
	for entry in data:
		literal[entry["meaning"]["id"]] = entry["signal"]
	for meaning in all_meanings:
		if not literal.has(meaning["id"]):
			literal[meaning["id"]] = _random_signal(rng)

	var shape_votes := {}
	var motion_votes := {}
	for entry in data:
		var form: String = entry["signal"]
		var shape: String = entry["meaning"]["shape"]
		var motion: String = entry["meaning"]["motion"]
		var prefix := form.substr(0, 2)
		var suffix := form.substr(maxi(0, form.length() - 2), 2)
		if not shape_votes.has(shape):
			shape_votes[shape] = {}
		if not motion_votes.has(motion):
			motion_votes[motion] = {}
		shape_votes[shape][prefix] = int(shape_votes[shape].get(prefix, 0)) + 1
		motion_votes[motion][suffix] = int(motion_votes[motion].get(suffix, 0)) + 1

	var shape_words := {}
	for shape in SHAPES:
		shape_words[shape] = _best_vote(shape_votes.get(shape, {}), rng, _teacher_part(teacher, all_meanings, "shape", shape, true))
	var motion_words := {}
	for motion in MOTIONS:
		motion_words[motion] = _best_vote(motion_votes.get(motion, {}), rng, _teacher_part(teacher, all_meanings, "motion", motion, false))

	# Each meaning is produced by the systematic pattern with probability
	# `pressure`, and by the literal form otherwise. That makes the parameter a
	# rate per meaning, so the metrics move smoothly instead of flipping.
	var result := {}
	for meaning in all_meanings:
		if rng.randf() < pressure:
			result[meaning["id"]] = str(shape_words[meaning["shape"]]) + str(motion_words[meaning["motion"]])
		else:
			result[meaning["id"]] = str(literal[meaning["id"]])
	return result


## When a feature value never appears in the sample, the learner keeps the form
## its model used for that value instead of inventing noise. This is an
## assumption of this implementation, stated in the lab panel.
static func _teacher_part(teacher: Dictionary, all_meanings: Array, feature: String, value: String, use_prefix: bool) -> String:
	for meaning in all_meanings:
		if str(meaning[feature]) != value:
			continue
		var form := str(teacher.get(meaning["id"], ""))
		if form.length() >= 2:
			return form.substr(0, 2) if use_prefix else form.substr(form.length() - 2, 2)
	return ""


static func _best_vote(votes: Dictionary, rng: RandomNumberGenerator, fallback := "") -> String:
	if votes.is_empty():
		if not fallback.is_empty():
			return fallback
		return SYLLABLES[rng.randi_range(0, SYLLABLES.size() - 1)]
	var best := ""
	var best_count := -1
	var keys: Array = votes.keys()
	keys.sort()
	for key in keys:
		var count := int(votes[key])
		if count > best_count:
			best_count = count
			best = str(key)
	return best


static func _measure(generation: int, language: Dictionary, previous: Dictionary, all_meanings: Array) -> Dictionary:
	var total := maxi(1, all_meanings.size())
	var unique := {}
	var correct := 0
	for meaning in all_meanings:
		var form := str(language.get(meaning["id"], ""))
		unique[form] = true
		if form == str(previous.get(meaning["id"], "")):
			correct += 1
	return {
		"generation": generation,
		"expressivity": float(unique.size()) / float(total),
		"transmission_accuracy": float(correct) / float(total),
		"structural_regularity": regularity(language),
	}


## 1.0 means every meaning with the same shape shares its first syllable and
## every meaning with the same motion shares its last syllable.
static func regularity(language: Dictionary) -> float:
	var shape_score := _feature_consistency(language, "shape", true)
	var motion_score := _feature_consistency(language, "motion", false)
	return clampf((shape_score + motion_score) * 0.5, 0.0, 1.0)


static func _feature_consistency(language: Dictionary, feature: String, use_prefix: bool) -> float:
	var groups := {}
	for meaning in meanings():
		var form := str(language.get(meaning["id"], ""))
		if form.length() < 2:
			continue
		var part := form.substr(0, 2) if use_prefix else form.substr(form.length() - 2, 2)
		var key := str(meaning[feature])
		if not groups.has(key):
			groups[key] = []
		groups[key].append(part)
	if groups.is_empty():
		return 0.0
	var total := 0.0
	for key in groups.keys():
		var parts: Array = groups[key]
		var counts := {}
		for part in parts:
			counts[part] = int(counts.get(part, 0)) + 1
		var best := 0
		for part in counts.keys():
			best = maxi(best, int(counts[part]))
		total += float(best) / float(parts.size())
	return total / float(groups.size())


## A fixed-parameter comparison run for the same seed. The UI shows both, so a
## learner can see what the parameters did.
static func baseline(seed_value: int, generations: int) -> Dictionary:
	var params := {"bottleneck": 12, "copy_error": 0.0, "pressure": 0.0}
	return run(params, seed_value, generations)
