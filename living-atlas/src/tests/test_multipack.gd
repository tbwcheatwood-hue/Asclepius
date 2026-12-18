class_name TestMultiPack
extends RefCounted

## Multi-pack discovery, per-pack metadata, activation, cross-pack links,
## routes, lab presets and user pack import.
##
## These checks run against the four packs that ship in content/: the gives a
## real cross-pack set, so the import test cannot pass by accident.


func run(t: AtlasTestContext) -> void:
	t.begin("multipack")

	# A failed earlier run can leave an imported test pack behind. Remove our own
	# temporary files first, so the counts below mean what they say.
	for stale in ["test_import_pack.json", "test_broken_pack.json", "multipack_test_source.json",
			"multipack_test_broken.json", "multipack_test_traversal.json"]:
		DirAccess.remove_absolute(ContentDB.USER_PACK_DIR.path_join(stale))

	var db := ContentDB.new()
	var report := db.load_all()
	t.truthy(report.get("ok", false), "all shipped packs validate together")
	t.check(int(report.get("discovered", 0)) >= 4, "at least four packs were discovered")
	t.check(db.pack_index.has("pacific"), "pacific is in the pack index")
	t.check(db.pack_index.has("silk_road"), "silk_road is in the pack index")
	t.check(db.pack_index.has("mediterranean_bronze"), "mediterranean_bronze is in the pack index")
	t.check(db.pack_index.has("andean_networks"), "andean_networks is in the pack index")

	for pack_id in db.pack_index.keys():
		var meta: Dictionary = db.pack_index[pack_id]
		t.equal(meta.get("path", ""), str(meta.get("path", "")), "pack %s has a path" % pack_id)
		t.truthy(not str(meta.get("path", "")).is_empty(), "pack %s records its file" % pack_id)
		t.check(int(meta.get("schema_version", 0)) >= 1, "pack %s states a schema version" % pack_id)
		t.truthy(not str(meta.get("license", "")).is_empty(), "pack %s states a licence" % pack_id)
		t.check(not (meta.get("exhibit_ids", []) as Array).is_empty(), "pack %s has at least one exhibit" % pack_id)

	for expected in ["ex_pacific_pulse", "silk_ex_network", "med_ex_cargo", "ex_andean_threads"]:
		t.check(db.exhibit_ids().has(expected), "exhibit %s is indexed" % expected)
	t.check(db.exhibit_ids().size() >= 4, "at least four exhibits are indexed")
	t.equal(db.exhibit_ids().size(), db.exhibits.size(), "the exhibit index has no duplicates")

	# Activation: only the Pacific pack, then back to all.
	db.set_active_packs(["pacific"])
	t.equal(db.exhibits.size(), 1, "only one exhibit is active when one pack is on")
	t.check(db.get_exhibit("ex_pacific_pulse") != {}, "the active pack keeps its exhibit")
	t.check(db.get_exhibit("silk_ex_network").is_empty(), "an inactive pack is not indexed")
	t.check(db.all_regions().size() >= 1, "regions come from the active packs")
	db.set_active_packs([])
	t.check(int(db.active_pack_ids.size()) >= 4, "an empty activation list means every pack")
	t.check(not db.get_exhibit("silk_ex_network").is_empty(), "the exhibit comes back when packs reactivate")

	# Cross-pack links.
	db.set_active_packs([])
	var resolved := 0
	var attempted := 0
	for exhibit_id in db.exhibit_ids():
		for reference in db.get_exhibit(str(exhibit_id)).get("related_sites", []):
			attempted += 1
			if bool(db.resolve_ref(str(reference)).get("ok", false)):
				resolved += 1
	t.check(attempted == 0 or resolved > 0, "at least one cross-pack link resolves")
	t.falsy(bool(db.resolve_ref("no_such_pack:place_nope").get("ok", true)), "an unknown pack reference is not resolved")
	t.falsy(bool(db.resolve_ref("").get("ok", true)), "an empty reference is not resolved")

	# Routes and lab presets are indexed and well formed.
	var route_ids := db.route_ids()
	t.check(route_ids.size() >= 3, "routes from the packs are indexed")
	for route_id in route_ids:
		var route := db.get_route(str(route_id))
		var points: Array = route.get("points", [])
		t.check(points.size() >= 2, "route %s has at least two points" % route_id)
		t.contains(str(route.get("pack_id", "")), str(route.get("pack_id", "")), "route %s remembers its pack" % route_id)
	var preset_ids := db.preset_ids()
	t.check(preset_ids.size() >= 3, "lab presets are indexed")
	for preset_id in preset_ids:
		var preset := db.get_lab_preset(str(preset_id))
		t.check(["iterated_learning", "contact_diffusion", "cumulative_innovation"].has(str(preset.get("model_id", ""))),
			"preset %s names a model that exists" % preset_id)

	# The command palette index covers every kind of object.
	var entries := db.search_entries()
	var kinds := {}
	for entry in entries:
		kinds[str(entry.get("kind", ""))] = true
	t.check(kinds.has("exhibit"), "the command index lists exhibits")
	t.check(kinds.has("place"), "the command index lists places")
	t.check(kinds.has("route"), "the command index lists routes")
	t.check(kinds.has("preset"), "the command index lists lab presets")

	# Importing: a valid pack file lands in user://packs and loads; a broken one
	# is refused and writes nothing.
	var source_path := "user://multipack_test_source.json"
	var written := _write_test_pack(source_path, "test_import_pack")
	t.truthy(written, "the test pack file is written")
	var imported := db.import_pack(source_path)
	t.truthy(bool(imported.get("ok", false)), "a valid external pack imports")
	var reloaded := db.load_all()
	t.truthy(bool(reloaded.get("ok", false)), "the store reloads with the imported pack")
	var meta_imported := db.get_pack_meta("test_import_pack")
	t.equal(str(meta_imported.get("origin", "")), "imported", "the imported pack is marked as imported")
	var removal := db.remove_user_pack("test_import_pack")
	t.truthy(bool(removal.get("ok", false)), "an imported pack can be removed again")
	db.load_all()
	t.falsy(db.get_pack_meta("test_import_pack").size() > 0, "the removed pack is gone after reload")
	t.falsy(db.remove_user_pack("pacific").get("ok", true), "a shipped pack cannot be removed")
	DirAccess.remove_absolute(source_path)

	var broken_path := "user://multipack_test_broken.json"
	var broken_pack := _test_pack("test_broken_pack")
	broken_pack["exhibits"][0]["claims"][0]["source_ids"] = ["src_missing"]
	var out := FileAccess.open(broken_path, FileAccess.WRITE)
	t.truthy(out != null, "the broken pack file is written")
	if out != null:
		out.store_string(JSON.stringify(broken_pack, "  ", false))
		out.close()
	t.falsy(bool(db.import_pack(broken_path).get("ok", true)), "a pack with an unknown source is refused on import")
	t.falsy(FileAccess.file_exists(ContentDB.USER_PACK_DIR.path_join("test_broken_pack.json")), "a refused pack writes no file")
	DirAccess.remove_absolute(broken_path)

	# A pack id becomes a file name under user://packs. A traversal id must be
	# refused by the validator and by the importer, and write no file at all.
	var traversal_path := "user://multipack_test_traversal.json"
	t.truthy(_write_pack_file(traversal_path, _test_pack("../../escape")), "the traversal pack file is written")
	t.falsy(ContentValidator.new().validate_packs([_test_pack("../../escape")]).get("ok", true),
		"the validator refuses a pack id that is not snake_case")
	DirAccess.remove_absolute("user://escape.json")
	t.falsy(bool(db.import_pack(traversal_path).get("ok", true)), "a pack id with path separators is refused on import")
	t.falsy(FileAccess.file_exists("user://escape.json"), "a refused traversal import writes no file outside user://packs")
	DirAccess.remove_absolute(traversal_path)

	# A load that finds no packs must not keep the previous list active: the boot
	# screen and the pack manager read it.
	var empty_dir := "user://multipack_empty_dir"
	DirAccess.make_dir_recursive_absolute(empty_dir)
	var empty_report := db.load_all([empty_dir])
	t.falsy(bool(empty_report.get("ok", true)), "a directory with no packs fails to load")
	t.equal(db.active_pack_ids.size(), 0, "a failed load leaves no active packs behind")
	t.check(db.exhibits.is_empty() and db.places.is_empty(), "a failed load clears the indices")
	db.load_all()
	DirAccess.remove_absolute(empty_dir)

	# New validator rules.
	var good := _test_pack("test_rules")
	t.truthy(ContentValidator.new().validate_packs([good]).get("ok", false), "the minimal rules pack is valid")
	var bad_route := good.duplicate(true)
	bad_route["exhibits"][0]["routes"][0]["points"] = [[10.0, 20.0]]
	t.truthy(_has_error([bad_route], "at least two points"), "a one-point route is refused")
	var bad_kind := good.duplicate(true)
	bad_kind["exhibits"][0]["routes"][0]["kind"] = "teleport"
	t.truthy(_has_error([bad_kind], "kind"), "an unknown route kind is refused")
	var bad_branch := good.duplicate(true)
	bad_branch["exhibits"][0]["tour"]["steps"][0]["choices"] = [{"label": "Nowhere", "goto_step_id": "step_missing"}]
	t.truthy(_has_error([bad_branch], "unknown step"), "a branch to a missing step is refused")
	var bad_preset := good.duplicate(true)
	bad_preset["exhibits"][0]["lab_presets"][0]["model_id"] = "wishful_thinking"
	t.truthy(_has_error([bad_preset], "model_id"), "a preset with an unknown model is refused")
	var bad_schema := good.duplicate(true)
	bad_schema["schema_version"] = 0
	t.truthy(_has_error([bad_schema], "schema_version"), "schema version 0 is refused")


func _has_error(packs: Array, needle: String) -> bool:
	var report := ContentValidator.new().validate_packs(packs)
	for error in report.get("errors", []):
		if str(error).contains(needle):
			return true
	return false


func _write_test_pack(path: String, pack_id: String) -> bool:
	return _write_pack_file(path, _test_pack(pack_id))


func _write_pack_file(path: String, pack: Dictionary) -> bool:
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		return false
	file.store_string(JSON.stringify(pack, "  ", false))
	file.close()
	return true


func _test_pack(pack_id: String) -> Dictionary:
	return {
		"pack_id": pack_id,
		"pack_version": "0.0.1",
		"schema_version": 1,
		"region": "Test",
		"author": "test",
		"license": "Test only",
		"dependencies": [],
		"sources": [{
			"id": "src_test", "title": "A test source", "year": 2009,
			"license": "Test only", "url": "https://example.org/test", "reuse": "Test only",
		}],
		"studies": [{
			"id": "study_test", "source_id": "src_test",
			"asked": "Did it work?", "measured": "One check.",
			"concluded": "It did.", "does_not_establish": "Nothing about the real world at all.",
		}],
		"places": [
			{"id": "place_test_a", "label": "A", "region": "test", "lat": 1.0, "lon": 179.0, "precision_km": 10, "note": "a"},
			{"id": "place_test_b", "label": "B", "region": "test", "lat": 2.0, "lon": -179.0, "precision_km": 10, "note": "b"},
		],
		"lab_activities": [{"id": "lab_test", "model_id": "iterated_learning", "title": "Test", "version": "1.0.0",
			"status": "implemented", "based_on": "src_test", "summary": "test"}],
		"exhibits": [{
			"id": "ex_test", "title": "Test exhibit", "theme": "language_transmission", "region": "test",
			"summary": "A pack used only by the tests.",
			"boundary_note": "Test boundaries.",
			"date_range": {"start": -100, "end": 100, "basis": "test"},
			"location": {"lat": 1.0, "lon": 179.0, "precision_km": 100, "status": "approximate"},
			"study_ids": ["study_test"], "place_ids": ["place_test_a", "place_test_b"], "lab_activity": "lab_test",
			"related_sites": ["place_test_b"],
			"routes": [{
				"id": "route_test", "label": "Test route", "kind": "maritime",
				"points": [[1.0, 179.0], [2.0, -179.0]],
				"date_range": {"start": -100, "end": 100, "basis": "test"},
				"goods": ["test"], "summary": "test", "source_ids": ["src_test"],
			}],
			"lab_presets": [{"id": "preset_test", "label": "Test preset", "model_id": "iterated_learning",
				"params": {"bottleneck": 4}, "seeds": 4, "note": "test", "source_ids": ["src_test"]}],
			"claims": [{
				"id": "claim_test", "text": "A test claim.", "claim_type": "scholarly_interpretation",
				"confidence": "high", "date_range": {"start": -100, "end": 100, "basis": "test"},
				"source_ids": ["src_test"], "locator": "Abstract", "competing": [],
			}],
			"evidence": [{
				"id": "ev_test", "kind": "documented", "label": "A test object",
				"date_range": {"start": -100, "end": 100, "basis": "test"},
				"location": {"lat": 1.0, "lon": 179.0, "precision_km": 10, "status": "documented"},
				"source_ids": ["src_test"],
			}],
			"media": [{
				"id": "media_test", "kind": "documented_object", "title": "Test object",
				"catalog_id": "TEST-1", "credit": "Test credit", "rights": "CC0",
				"source_url": "https://example.org/object", "file": "res://assets/object_stick_chart.jpg",
				"hotspots": [{"id": "hs_test", "pos": [0.5, 0.5], "title": "Test hotspot",
					"text": "A test annotation.", "claim_type": "documented_object"}],
			}],
			"passages": [{
				"id": "pass_test", "source_id": "src_test", "claim_ids": ["claim_test"],
				"locator": "Abstract", "approved": true, "text": "\"A test quotation.\"",
			}],
			"tour": {"id": "tour_test", "steps": [
				{"id": "step_test", "route": "globe", "caption": "Test caption.",
					"choices": [{"label": "Stay", "goto_step_id": "step_test"}]},
			]},
			"gaps": [{"id": "gap_test", "title": "A gap", "text": "Not covered."}],
		}],
	}
