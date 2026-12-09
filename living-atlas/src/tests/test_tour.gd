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

	t.falsy(Speech.speak(""), "speaking empty text is refused without an error")
	t.check(Speech.available() == false or Speech.available() == true, "the speech availability check returns a boolean")
