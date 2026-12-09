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
		t.equal(_sha256(shipped), str((item as Dictionary).get("sha256", "")),
			"the provenance hash matches the shipped file %s" % shipped)
		var size := _image_size(shipped)
		t.equal(size, Vector2i(int((item as Dictionary).get("width", 0)), int((item as Dictionary).get("height", 0))),
			"the provenance dimensions match the shipped file %s" % shipped)
		var raw_path := "res://" + str((item as Dictionary).get("local_file", ""))
		if FileAccess.file_exists(raw_path) and (item as Dictionary).has("raw_sha256"):
			t.equal(_sha256(raw_path), str((item as Dictionary)["raw_sha256"]),
				"the raw hash matches the cached download %s" % raw_path)
	var stick_chart: Dictionary = {}
	for item in items:
		if str((item as Dictionary).get("id", "")) == "stick_chart_1884":
			stick_chart = item
	t.truthy(str(stick_chart.get("date_of_object", "")).contains("1884"), "the object date is the collection year, not the photo date")
	t.check(not str(stick_chart.get("date_of_photograph", "")).contains("1884"), "the photograph date is kept separate")

	# The Pacific study must cite the study, not the commentary that discusses it.
	t.equal(str(db.get_source("src_gray2009").get("doi", "")), "10.1126/science.1166858",
		"the Pacific study cites the study DOI, not the commentary")
	for warning in report.get("warnings", []):
		t.check(not str(warning).contains("related site"), "the shipped packs have no unresolved related site (%s)" % str(warning))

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

	# A wrong container type is an error, not a silent skip.
	var bad_container := good.duplicate(true)
	bad_container["sources"] = "not a list"
	t.truthy(_has_error([bad_container], "must be a list"), "a sources value that is not a list is refused")
	var bad_exhibits := good.duplicate(true)
	bad_exhibits["exhibits"] = {"id": "ex_test"}
	t.truthy(_has_error([bad_exhibits], "must be a list"), "an exhibits value that is not a list is refused")

	# A study may not cite a source that does not exist.
	var bad_study_source := good.duplicate(true)
	bad_study_source["studies"][0]["source_id"] = "src_missing"
	t.truthy(_has_error([bad_study_source], "unknown source"), "a study citing an unknown source is refused")

	# Duplicate ids are caught for every kind the index stores by id.
	var dup_hotspot := good.duplicate(true)
	dup_hotspot["exhibits"][0]["media"][0]["hotspots"].append(dup_hotspot["exhibits"][0]["media"][0]["hotspots"][0].duplicate(true))
	t.truthy(_has_error([dup_hotspot], "duplicate hotspot id"), "a duplicate hotspot id is refused")
	var dup_route := good.duplicate(true)
	dup_route["exhibits"][0]["routes"] = [_route("route_test"), _route("route_test")]
	t.truthy(_has_error([dup_route], "duplicate route id"), "a duplicate route id is refused")
	var dup_preset := good.duplicate(true)
	dup_preset["exhibits"][0]["lab_presets"] = [_preset("preset_test"), _preset("preset_test")]
	t.truthy(_has_error([dup_preset], "duplicate lab preset id"), "a duplicate lab preset id is refused")
	var dup_passage := good.duplicate(true)
	dup_passage["exhibits"][0]["passages"].append(dup_passage["exhibits"][0]["passages"][0].duplicate(true))
	t.truthy(_has_error([dup_passage], "duplicate passage id"), "a duplicate passage id is refused")
	var dup_theme := good.duplicate(true)
	dup_theme["themes"].append(dup_theme["themes"][0].duplicate(true))
	t.truthy(_has_error([dup_theme], "duplicate theme id"), "a duplicate theme id is refused")

	# An unknown theme or region is refused.
	var bad_theme := good.duplicate(true)
	bad_theme["exhibits"][0]["theme"] = "no_such_theme"
	t.truthy(_has_error([bad_theme], "unknown theme"), "an exhibit with an undeclared theme is refused")
	var bad_region := good.duplicate(true)
	bad_region["exhibits"][0]["region"] = "no_such_region"
	t.truthy(_has_error([bad_region], "unknown region"), "an exhibit with an undeclared region is refused")

	# Cross-pack links resolve against every loaded pack, in any order.
	var bad_related := good.duplicate(true)
	bad_related["exhibits"][0]["related_sites"] = ["place_missing"]
	t.truthy(_has_error([bad_related], "related site"), "an unknown related site is refused, not only warned")

	var linked := good.duplicate(true)
	linked["exhibits"][0]["related_sites"] = ["test_other:place_other"]
	var other := _second_pack()
	t.truthy(_validate([linked, other]).get("ok", false), "a valid cross-pack related site is accepted")
	t.falsy(_has_warning([linked, other], "related site"), "a valid cross-pack related site does not warn")
	t.truthy(_validate([other, linked]).get("ok", false), "the cross-pack check does not depend on pack order")
	t.falsy(_has_warning([other, linked], "related site"), "the reverse order does not warn either")

	t.equal(ContentValidator.new().validate_packs([]).get("ok", true), false, "an empty pack list fails")


func _validate(packs: Array) -> Dictionary:
	return ContentValidator.new().validate_packs(packs)


func _has_error(packs: Array, needle: String) -> bool:
	var report := _validate(packs)
	for error in report.get("errors", []):
		if str(error).contains(needle):
			return true
	return false


func _has_warning(packs: Array, needle: String) -> bool:
	var report := _validate(packs)
	for warning in report.get("warnings", []):
		if str(warning).contains(needle):
			return true
	return false


func _sha256(path: String) -> String:
	var context := HashingContext.new()
	context.start(HashingContext.HASH_SHA256)
	context.update(FileAccess.get_file_as_bytes(path))
	return context.finish().hex_encode()


func _image_size(path: String) -> Vector2i:
	var texture := load(path)
	if texture is Texture2D:
		var image := (texture as Texture2D).get_image()
		if image != null:
			return image.get_size()
	var file_image := Image.load_from_file(path)
	return file_image.get_size() if file_image != null else Vector2i.ZERO


func _route(route_id: String) -> Dictionary:
	return {
		"id": route_id,
		"label": "A test route",
		"kind": "overland",
		"points": [[1.0, 179.0], [2.0, 178.0]],
		"date_range": {"start": -100, "end": 100, "basis": "test"},
	}


func _preset(preset_id: String) -> Dictionary:
	return {
		"id": preset_id,
		"label": "A test preset",
		"model_id": "iterated_learning",
		"params": {"bottleneck": 4, "copy_error": 0.1, "pressure": 0.8},
		"seeds": 1,
	}


## A second valid pack. Its ids are distinct, because sources, studies and
## places share one index across packs.
func _second_pack() -> Dictionary:
	var pack := _valid_pack()
	pack["pack_id"] = "test_other"
	pack["sources"][0]["id"] = "src_other"
	pack["studies"][0] = {
		"id": "study_other",
		"source_id": "src_other",
		"asked": "Did the second test pass?",
		"measured": "One check.",
		"concluded": "It did.",
		"does_not_establish": "It does not establish anything about the real world.",
	}
	pack["places"][0] = {"id": "place_other", "label": "Other place", "lat": 2.0, "lon": 178.0, "region": "remote_oceania"}
	pack["exhibits"][0]["id"] = "ex_other"
	pack["exhibits"][0]["study_ids"] = ["study_other"]
	pack["exhibits"][0]["place_ids"] = ["place_other"]
	pack["exhibits"][0]["claims"][0]["id"] = "claim_other"
	pack["exhibits"][0]["claims"][0]["source_ids"] = ["src_other"]
	pack["exhibits"][0]["evidence"][0]["id"] = "ev_other"
	pack["exhibits"][0]["evidence"][0]["source_ids"] = ["src_other"]
	pack["exhibits"][0]["media"][0]["id"] = "media_other"
	pack["exhibits"][0]["media"][0]["hotspots"][0]["id"] = "hs_other"
	pack["exhibits"][0]["passages"][0]["id"] = "pass_other"
	pack["exhibits"][0]["passages"][0]["source_id"] = "src_other"
	pack["exhibits"][0]["tour"]["steps"][0]["id"] = "step_other"
	return pack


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
		"themes": [{"id": "language_transmission", "label": "Language transmission"}],
		"regions": [{"id": "remote_oceania", "label": "Remote Oceania"}],
		"places": [{"id": "place_test", "label": "Test place", "lat": 1.0, "lon": 179.0, "region": "remote_oceania"}],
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
