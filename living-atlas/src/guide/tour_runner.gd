class_name TourRunner
extends Node

## The scripted tour. Human-written steps, captions, and an optional system
## voice. It needs no model, no network and no account.
##
## The tour only moves when the learner asks: Next, Back, Play or Pause. The AI
## guide has no access to this object and cannot advance it.

signal step_changed(index: int, step: Dictionary)
signal playback_changed(playing: bool)
signal finished()

var tour: Dictionary = {}
var index := 0
var playing := false
var speed := 1.0
var _elapsed := 0.0


func load_tour(new_tour: Dictionary) -> void:
	tour = new_tour
	index = 0
	playing = false
	_elapsed = 0.0


func step_count() -> int:
	return (tour.get("steps", []) as Array).size()


func current() -> Dictionary:
	var steps: Array = tour.get("steps", [])
	if steps.is_empty():
		return {}
	return steps[clampi(index, 0, steps.size() - 1)]


func at_end() -> bool:
	return index >= step_count() - 1


func start() -> void:
	if step_count() == 0:
		return
	index = 0
	playing = true
	_elapsed = 0.0
	step_changed.emit(index, current())
	playback_changed.emit(true)


func next() -> void:
	if index + 1 >= step_count():
		playing = false
		playback_changed.emit(false)
		finished.emit()
		return
	index += 1
	_elapsed = 0.0
	step_changed.emit(index, current())


func previous() -> void:
	if index <= 0:
		return
	index -= 1
	_elapsed = 0.0
	step_changed.emit(index, current())


func toggle_play() -> void:
	playing = not playing
	_elapsed = 0.0
	playback_changed.emit(playing)


func stop() -> void:
	playing = false
	index = 0
	_elapsed = 0.0
	playback_changed.emit(false)


func _process(delta: float) -> void:
	if not playing:
		return
	_elapsed += delta
	var step := current()
	var hold := float(step.get("seconds", 9.0)) / maxf(0.25, speed)
	if _elapsed >= hold:
		_elapsed = 0.0
		next()
