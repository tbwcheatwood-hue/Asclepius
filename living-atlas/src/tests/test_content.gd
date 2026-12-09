class_name TestContent
extends RefCounted

## The validator is the contract for every claim in the app.


func run(t: AtlasTestContext) -> void:
	t.begin("content")

	var db := ContentDB.new()
	var report := db.load_all()
	t.truthy(report.get("ok", false), "the shipped pack validates")
	t.check(db.packs.size() >= 1, "at least one pack loaded")
	t.truthy(db.get_pack_meta("pacific").get("ok", false), "the pacific pack is in the index")
	t.truthy(not db.get_exhibit("ex_pacific_pulse").is_empty(), "the Pacific exhibit is present")
	t.equal(db.claims_for_exhibit("ex_pacific_pulse").size(), 9, "nine claims in the exhibit")
	t.equal(db.approved_passages("ex_pacific_pulse", ["claim_object_gap"], 5).size(), 1, "one approved passage for the object-gap claim")

	var exhibit := db.get_exhibit("ex_pacific_pulse")
	for claim in exhibit.get("claims", []):
		t.check(not (claim.get("source_ids", []) as Array).is_empty(), "claim %s has a source" % str(claim.get("id")))
		t.check(db.get_claim("ex_pacific_pulse", str(claim.get("id"))) != {}, "claim %s is addressable by id" % str(claim.get("id")))

	var media: Dictionary = (exhibit.get("media", []) as Array)[0]
	t.truthy(str(media.get("rights", "")).contains("CC0"), "the object has item-level rights")
	t.truthy(not str(media.get("catalog_id", "")).is_empty(), "the object has a catalogue id")
	t.equal((media.get("hotspots", []) as Array).size(), 3, "three hotspots on the object")

	# Item-level provenance must point at files that actually ship.
	var provenance := JSON.new()
	t.equal(provenance.parse(FileAccess.get_file_as_string("res://assets/provenance.json")), OK, "provenance.json parses")
	var items: Array = (provenance.data as Dictionary).get("items", []) if provenance.data is Dictionary else []
	t.equal(items.size(), 2, "provenance lists the two shipped media items")
	for item in items:
		var shipped := str((item as Dictionary).get("file", ""))
		t.truthy(ResourceLoader.exists(shipped), "provenance file %s exists" % shipped)
		var shipped_file := str((item as Dictionary).get("shipped_file", ""))
		t.truthy(FileAccess.file_exists("res://" + shipped_file), "provenance names the shipped copy %s" % shipped_file)

	# A minimal valid pack, then one broken copy per rule.
	var good := _valid_pack()
	t.truthy(_validate([good]).get("ok", false), "the minimal pack is valid")

	var missing_source := good.duplicate(true)
	missing_source["exhibits"][0]["claims"][0]["source_ids"] = ["src_missing"]
	t.truthy(_has_error([missing_source], "unknown source"), "a claim with an unknown source is refused")

	var no_source := good.duplicate(true)
	no_source["exhibits"][0]["claims"][0]["source_ids"] = []
	t.truthy(_has_error([no_source], "no source_ids"), "a claim without a source is refused")

	var bad_type := good.duplicate(true)
	bad_type["exhibits"][0]["claims"][0]["claim_type"] = "vibes"
	t.truthy(_has_error([bad_type], "claim_type"), "an unknown claim type is refused")

	var bad_confidence := good.duplicate(true)
	bad_confidence["exhibits"][0]["claims"][0]["confidence"] = "certain"
	t.truthy(_has_error([bad_confidence], "confidence"), "an unknown confidence level is refused")

	var bad_date := good.duplicate(true)
	bad_date["exhibits"][0]["date_range"] = {"start": 1900, "end": 1800, "basis": "test"}
	t.truthy(_has_error([bad_date], "starts after it ends"), "a reversed date range is refused")

	var year_zero := good.duplicate(true)
	year_zero["exhibits"][0]["claims"][0]["date_range"] = {"start": 0, "end": 10, "basis": "test"}
	t.truthy(_has_error([year_zero], "invalid year"), "year zero is refused in a date range")

	var duplicate := good.duplicate(true)
	duplicate["exhibits"][0]["claims"].append(duplicate["exhibits"][0]["claims"][0])
	t.truthy(_has_error([duplicate], "duplicate claim id"), "a duplicate id is refused")

	var no_rights := good.duplicate(true)
	no_rights["exhibits"][0]["media"][0]["rights"] = ""
	t.truthy(_has_error([no_rights], "has no 'rights'"), "media without rights is refused")

	var missing_file := good.duplicate(true)
	missing_file["exhibits"][0]["media"][0]["file"] = "res://assets/does_not_exist.jpg"
	t.truthy(_has_error([missing_file], "file does not exist"), "media pointing at a missing file is refused")

	var bad_hotspot := good.duplicate(true)
	bad_hotspot["exhibits"][0]["media"][0]["hotspots"][0]["pos"] = [1.4, 0.2]
	t.truthy(_has_error([bad_hotspot], "inside 0..1"), "a hotspot outside the image is refused")

	var bad_study := good.duplicate(true)
	bad_study["exhibits"][0]["study_ids"] = ["study_missing"]
	t.truthy(_has_error([bad_study], "unknown study"), "an exhibit pointing at a missing study is refused")

	var bad_tour := good.duplicate(true)
	bad_tour["exhibits"][0]["tour"] = {"id": "t", "steps": [{"id": "s", "route": "nowhere", "caption": "x"}]}
	t.truthy(_has_error([bad_tour], "has route"), "a tour step with an unknown route is refused")

	var bad_passage := good.duplicate(true)
	bad_passage["exhibits"][0]["passages"][0]["source_id"] = "src_missing"
	t.truthy(_has_error([bad_passage], "unknown source"), "a passage from an unknown source is refused")

	t.equal(ContentValidator.new().validate_packs([]).get("ok", true), false, "an empty pack list fails")


func _validate(packs: Array) -> Dictionary:
	return ContentValidator.new().validate_packs(packs)


func _has_error(packs: Array, needle: String) -> bool:
	var report := _validate(packs)
	for error in report.get("errors", []):
		if str(error).contains(needle):
			return true
	return false


func _valid_pack() -> Dictionary:
	return {
		"pack_id": "test",
		"pack_version": "0.0.1",
		"sources": [{
			"id": "src_test",
			"title": "A test source",
			"year": 2009,
			"license": "Test only",
			"url": "https://example.org/test",
			"reuse": "Test only",
		}],
		"studies": [{
			"id": "study_test",
			"source_id": "src_test",
			"asked": "Did the test pass?",
			"measured": "One check.",
			"concluded": "It did.",
			"does_not_establish": "It does not establish anything about the real world.",
		}],
		"places": [{"id": "place_test", "label": "Test place", "lat": 1.0, "lon": 179.0}],
		"lab_activities": [{"id": "lab_test", "model_id": "iterated_learning", "version": "1.0.0"}],
		"exhibits": [{
			"id": "ex_test",
			"title": "Test exhibit",
			"theme": "language_transmission",
			"region": "remote_oceania",
			"summary": "A pack used only by the tests.",
			"boundary_note": "Test boundaries.",
			"date_range": {"start": -100, "end": 100, "basis": "test"},
			"location": {"lat": 1.0, "lon": 179.0, "precision_km": 100, "status": "approximate"},
			"study_ids": ["study_test"],
			"place_ids": ["place_test"],
			"lab_activity": "lab_test",
			"claims": [{
				"id": "claim_test",
				"text": "A test claim.",
				"claim_type": "scholarly_interpretation",
				"confidence": "high",
				"date_range": {"start": -100, "end": 100, "basis": "test"},
				"source_ids": ["src_test"],
				"locator": "Abstract",
				"competing": [],
			}],
			"evidence": [{
				"id": "ev_test",
				"kind": "documented",
				"label": "A test object",
				"date_range": {"start": -100, "end": 100, "basis": "test"},
				"location": {"lat": 1.0, "lon": 179.0, "precision_km": 10, "status": "documented"},
				"source_ids": ["src_test"],
			}],
			"media": [{
				"id": "media_test",
				"kind": "documented_object",
				"title": "Test object",
				"catalog_id": "TEST-1",
				"credit": "Test credit",
				"rights": "CC0",
				"source_url": "https://example.org/object",
				"file": "res://assets/object_stick_chart.jpg",
				"hotspots": [{
					"id": "hs_test",
					"pos": [0.5, 0.5],
					"title": "Test hotspot",
					"text": "A test annotation.",
					"claim_type": "documented_object",
				}],
			}],
			"passages": [{
				"id": "pass_test",
				"source_id": "src_test",
				"claim_ids": ["claim_test"],
				"locator": "Abstract",
				"approved": true,
				"text": "\"A test quotation.\"",
			}],
			"tour": {"id": "tour_test", "steps": [{"id": "step_test", "route": "globe", "caption": "Test caption."}]},
			"gaps": [{"id": "gap_test", "title": "A gap", "text": "Not covered."}],
		}],
	}
