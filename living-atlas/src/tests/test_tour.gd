class_name TestTour
extends RefCounted

## The scripted tour steps forward and back, stops at the end, and needs no
## model. Speech is optional, so the availability check must not fail headless.


func run(t: AtlasTestContext) -> void:
	t.begin("tour")

	var tour := TourRunner.new()
	tour.load_tour({
		"id": "tour_test",
		"steps": [
			{"id": "one", "title": "One", "caption": "First", "route": "globe", "seconds": 5.0},
			{"id": "two", "title": "Two", "caption": "Second", "route": "museum", "seconds": 5.0},
			{"id": "three", "title": "Three", "caption": "Third", "route": "lab", "seconds": 5.0},
		],
	})
	var steps: Array = []
	tour.step_changed.connect(func(index: int, _step: Dictionary) -> void: steps.append(index))
	var finished := [false]
	tour.finished.connect(func() -> void: finished[0] = true)

	t.equal(tour.step_count(), 3, "the tour counts its steps")
	tour.start()
	t.equal(tour.index, 0, "the tour starts at the first step")
	t.equal(tour.current().get("id", ""), "one", "the first step is current")
	tour.next()
	t.equal(tour.index, 1, "next moves one step")
	tour.previous()
	t.equal(tour.index, 0, "previous moves back")
	tour.previous()
	t.equal(tour.index, 0, "previous stops at the first step")
	tour.next()
	tour.next()
	t.equal(tour.at_end(), true, "the tour knows when it is at the end")
	tour.next()
	t.truthy(finished[0], "moving past the end finishes the tour")
	t.equal(tour.playing, false, "a finished tour stops playing")
	t.equal(steps, [0, 1, 0, 1, 2], "every move reports the step index")

	tour.load_tour({})
	t.equal(tour.step_count(), 0, "an empty tour has no steps")
	tour.start()
	t.equal(tour.index, 0, "starting an empty tour does nothing")

	tour.load_tour({"id": "speed", "steps": [{"id": "a", "route": "globe", "caption": "x", "seconds": 4.0}]})
	tour.speed = 2.0
	t.equal(tour.speed, 2.0, "the speed is adjustable")

	# --- branch buttons use the schema's goto_step_id ------------------------
	var choice_panel := GuidePanel.new()
	choice_panel._build()
	var picked: Array = []
	choice_panel.tour_action.connect(func(action: String) -> void: picked.append(action))
	choice_panel.show_choices([
		{"label": "Follow the sea", "goto_step_id": "sea"},
		{"label": "Older spelling", "goto": "land"},
	])
	var buttons := choice_panel._choices.get_children()
	t.equal(buttons.size(), 2, "every branch gets a button")
	t.falsy((buttons[0] as Button).disabled, "a goto_step_id branch is clickable")
	(buttons[0] as Button).emit_signal("pressed")
	t.equal(picked, ["goto:sea"], "a branch jumps to the step its pack names")
	t.falsy((buttons[1] as Button).disabled, "a legacy goto branch still works")
	(buttons[1] as Button).emit_signal("pressed")
	t.equal(picked, ["goto:sea", "goto:land"], "the fallback branch jumps too")
	choice_panel.free()

	t.falsy(Speech.speak(""), "speaking empty text is refused without an error")
	t.check(Speech.available() == false or Speech.available() == true, "the speech availability check returns a boolean")

	# --- pause and resume ----------------------------------------------------
	tour.load_tour({
		"id": "branch",
		"steps": [
			{"id": "start", "route": "globe", "caption": "Start here.", "seconds": 5.0,
				"choices": [{"label": "Follow the sea", "goto": "sea"}, {"label": "Follow the land", "goto": "land"}]},
			{"id": "sea", "route": "globe", "caption": "The sea route.", "seconds": 5.0},
			{"id": "land", "route": "globe", "caption": "The land route.", "seconds": 5.0},
		],
	})
	tour.start()
	t.truthy(tour.playing, "the tour starts playing")
	tour.toggle_play()
	t.falsy(tour.playing, "asking a question pauses the tour")
	t.equal(tour.index, 0, "a pause does not move the tour")
	tour.toggle_play()
	t.truthy(tour.playing, "the tour can resume from the same step")
	var choices: Array = tour.current().get("choices", [])
	t.equal(choices.size(), 2, "the stop offers two branches")
	var known: Array = []
	for step in tour.tour.get("steps", []):
		known.append(str((step as Dictionary).get("id", "")))
	for choice in choices:
		t.check(known.has(str((choice as Dictionary).get("goto", ""))), "every branch points at a step in this tour")
