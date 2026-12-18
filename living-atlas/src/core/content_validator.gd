class_name ContentValidator
extends RefCounted

## Validates exhibit packs before any of it reaches the screen.
##
## Errors stop a pack from being used. Warnings are shown in the boot report
## but do not block. The rules encode the promises the app makes:
## every claim has a source, every object has item-level rights, every study
## has its four sections, and no date or coordinate is silently out of range.

const CLAIM_TYPES := [
	"documented_object",
	"observation",
	"reconstruction",
	"scholarly_interpretation",
	"model",
]
const CONFIDENCE_LEVELS := ["high", "moderate", "low", "uncertain"]
const EVIDENCE_KINDS := ["observed", "documented", "inferred", "model"]
const MEDIA_KINDS := ["documented_object", "archival_photograph", "document", "reconstruction", "model_output"]
const STUDY_KEYS := ["asked", "measured", "concluded", "does_not_establish"]
const ID_PATTERN := "^[a-z0-9][a-z0-9_]*$"
const PACK_KEYS := ["pack_id", "pack_version", "sources", "studies", "places", "exhibits"]
const MODEL_IDS := ["iterated_learning", "contact_diffusion", "cumulative_innovation"]
const ROUTE_KINDS := ["maritime", "overland"]
const TOUR_ROUTES := ["globe", "museum", "lab"]

var errors: Array[String] = []
var warnings: Array[String] = []


func validate_packs(packs: Array) -> Dictionary:
	errors.clear()
	warnings.clear()
	if packs.is_empty():
		errors.append("no content packs were loaded")
		return report()

	var source_ids := {}
	var study_ids := {}
	var place_ids := {}
	var exhibit_ids := {}
	var media_ids := {}
	var claim_ids := {}
	var evidence_ids := {}
	var hotspot_ids := {}
	var route_ids := {}
	var passage_ids := {}
	var preset_ids := {}
	var theme_ids := {}
	var region_ids := {}
	var theme_owner := {}
	var region_owner := {}
	var theme_labels := {}
	var region_labels := {}
	var all_place_ids := _collect_ids(packs, "places")
	var lab_activity_ids := _collect_lab_activity_ids(packs)
	var pack_ids := _collect_pack_ids(packs)

	# First pass: metadata, list shapes and the taxonomy. Every later reference
	# check reads a complete set, so pack order cannot change the result.
	for pack in packs:
		if not (pack is Dictionary):
			errors.append("pack is not a JSON object")
			continue
		var pack_name := str(pack.get("pack_id", "<unnamed pack>"))
		for key in PACK_KEYS:
			if not pack.has(key):
				errors.append("%s: missing key '%s'" % [pack_name, key])
		_validate_pack_meta(pack_name, pack, pack_ids)
		for key in ["sources", "studies", "places", "exhibits", "lab_activities"]:
			_validate_list(pack_name, pack, key)
		_validate_taxonomy(pack_name, pack, "themes", "theme", theme_ids, theme_owner, theme_labels)
		_validate_taxonomy(pack_name, pack, "regions", "region", region_ids, region_owner, region_labels)

	# Second pass: the objects themselves.
	for pack in packs:
		if not (pack is Dictionary):
			continue
		var pack_name := str(pack.get("pack_id", "<unnamed pack>"))
		for source in _list(pack, "sources"):
			_validate_source(pack_name, source, source_ids)
		for study in _list(pack, "studies"):
			_validate_study(pack_name, study, study_ids)
		var declares_themes: bool = pack.has("themes") and pack["themes"] is Array and not (pack["themes"] as Array).is_empty()
		var declares_regions: bool = pack.has("regions") and pack["regions"] is Array and not (pack["regions"] as Array).is_empty()
		for place in _list(pack, "places"):
			_validate_place(pack_name, place, place_ids, region_ids, declares_regions)
		for exhibit in _list(pack, "exhibits"):
			_validate_exhibit(
				pack_name, exhibit, exhibit_ids, media_ids, claim_ids, evidence_ids,
				hotspot_ids, route_ids, passage_ids, preset_ids, source_ids, study_ids,
				all_place_ids, theme_ids, region_ids, declares_themes, declares_regions,
				lab_activity_ids, pack_ids
			)

	# Third pass: every study points at a source that exists in a loaded pack.
	for pack in packs:
		if not (pack is Dictionary):
			continue
		var pack_name := str(pack.get("pack_id", "<unnamed pack>"))
		for study in _list(pack, "studies"):
			if not (study is Dictionary):
				continue
			var study_dict: Dictionary = study
			var source_id := str(study_dict.get("source_id", ""))
			if not source_id.is_empty() and not source_ids.has(source_id):
				errors.append("%s: study '%s' cites unknown source '%s'" % [
					pack_name, str(study_dict.get("id", "?")), source_id])
	return report()


## A missing key is reported by the PACK_KEYS check; a key with the wrong type
## is reported here, and the loop that reads it sees an empty list.
func _validate_list(pack_name: String, pack: Dictionary, key: String) -> void:
	if not pack.has(key):
		return
	if not (pack[key] is Array):
		errors.append("%s: '%s' must be a list" % [pack_name, key])


func _list(pack: Dictionary, key: String) -> Array:
	var value: Variant = pack.get(key, [])
	return value if value is Array else []


func _collect_ids(packs: Array, key: String) -> Dictionary:
	var ids := {}
	for pack in packs:
		if not (pack is Dictionary):
			continue
		for item in _list(pack, key):
			if item is Dictionary and (item as Dictionary).has("id"):
				ids[str((item as Dictionary)["id"])] = true
	return ids


## Themes and regions are declared by packs and shared across them. A duplicate
## id with the same label is the same topic; a different label is ambiguous and
## warns, because the app keeps the first label it meets.
func _validate_taxonomy(pack_name: String, pack: Dictionary, key: String, kind: String, ids: Dictionary, owner: Dictionary, labels: Dictionary) -> void:
	if not pack.has(key):
		return
	if not (pack[key] is Array):
		errors.append("%s: '%s' must be a list" % [pack_name, key])
		return
	var local := {}
	for entry in pack[key]:
		if not (entry is Dictionary):
			errors.append("%s: %s entry is not an object" % [pack_name, kind])
			continue
		var entry_dict: Dictionary = entry
		var id := _check_id(kind, entry_dict, local, pack_name)
		var label := str(entry_dict.get("label", id))
		if ids.has(id):
			if str(labels.get(id, "")) != label:
				warnings.append("%s: %s id '%s' has label '%s' but %s declared it as '%s'" % [
					pack_name, kind, id, label, str(owner.get(id, "another pack")), str(labels.get(id, ""))])
		else:
			ids[id] = true
			owner[id] = pack_name
			labels[id] = label


func report() -> Dictionary:
	return {
		"ok": errors.is_empty(),
		"errors": errors.duplicate(),
		"warnings": warnings.duplicate(),
		"error_count": errors.size(),
		"warning_count": warnings.size(),
	}


func _collect_lab_activity_ids(packs: Array) -> Dictionary:
	var ids := {}
	for pack in packs:
		if not (pack is Dictionary):
			continue
		for activity in _list(pack, "lab_activities"):
			if activity is Dictionary and activity.has("id"):
				ids[str(activity["id"])] = true
	return ids


func _check_id(kind: String, item: Dictionary, seen: Dictionary, pack_name: String) -> String:
	if not item.has("id"):
		errors.append("%s: %s has no id" % [pack_name, kind])
		return ""
	var id := str(item["id"])
	var pattern := RegEx.new()
	pattern.compile(ID_PATTERN)
	if pattern.search(id) == null:
		errors.append("%s: %s id '%s' is not lowercase snake_case" % [pack_name, kind, id])
	if seen.has(id):
		errors.append("%s: duplicate %s id '%s'" % [pack_name, kind, id])
	seen[id] = true
	return id


func _validate_source(pack_name: String, source: Variant, seen: Dictionary) -> void:
	if not (source is Dictionary):
		errors.append("%s: source entry is not an object" % pack_name)
		return
	var id := _check_id("source", source, seen, pack_name)
	for key in ["title", "year", "license", "url"]:
		if str(source.get(key, "")).strip_edges().is_empty():
			errors.append("%s: source '%s' has no '%s'" % [pack_name, id, key])
	var year := int(source.get("year", 0))
	if not AtlasMath.is_valid_year(year):
		errors.append("%s: source '%s' has an invalid year %d" % [pack_name, id, year])
	if source.has("doi") and str(source["doi"]).contains(" "):
		errors.append("%s: source '%s' doi contains a space" % [pack_name, id])
	if not source.has("reuse"):
		warnings.append("%s: source '%s' does not state reuse rights" % [pack_name, id])


func _validate_study(pack_name: String, study: Variant, seen: Dictionary) -> void:
	if not (study is Dictionary):
		errors.append("%s: study entry is not an object" % pack_name)
		return
	var id := _check_id("study", study, seen, pack_name)
	for key in STUDY_KEYS:
		if str(study.get(key, "")).strip_edges().is_empty():
			errors.append("%s: study '%s' is missing '%s'" % [pack_name, id, key])
	if str(study.get("source_id", "")).is_empty():
		errors.append("%s: study '%s' has no source_id" % [pack_name, id])
	if not (study.get("does_not_establish") is String) or str(study.get("does_not_establish", "")).length() < 20:
		warnings.append("%s: study '%s' needs a fuller statement of what it does not establish" % [pack_name, id])


func _validate_place(pack_name: String, place: Variant, seen: Dictionary, region_ids: Dictionary, declares_regions := false) -> void:
	if not (place is Dictionary):
		errors.append("%s: place entry is not an object" % pack_name)
		return
	var id := _check_id("place", place, seen, pack_name)
	var region := str((place as Dictionary).get("region", ""))
	if region.is_empty():
		warnings.append("%s: place '%s' has no region" % [pack_name, id])
	elif not region_ids.has(region):
		# A pack that declares a region list must use it. A minimal pack without
		# one is not held to a taxonomy it never declared.
		if declares_regions:
			errors.append("%s: place '%s' names unknown region '%s'" % [pack_name, id, region])
		else:
			warnings.append("%s: place '%s' names region '%s', which no pack declares" % [pack_name, id, region])
	if not place.has("lat") or not place.has("lon"):
		errors.append("%s: place '%s' needs lat and lon" % [pack_name, id])
		return
	var lat := float(place["lat"])
	var lon := float(place["lon"])
	if lat < -90.0 or lat > 90.0:
		errors.append("%s: place '%s' latitude %f is out of range" % [pack_name, id, lat])
	if lon < -180.0 or lon > 180.0:
		errors.append("%s: place '%s' longitude %f is out of range" % [pack_name, id, lon])


func _validate_date_range(pack_name: String, owner: String, range_data: Variant, required := true) -> void:
	if not (range_data is Dictionary):
		if required:
			errors.append("%s: %s has no date_range" % [pack_name, owner])
		return
	var start := int(range_data.get("start", 0))
	var end := int(range_data.get("end", 0))
	if not AtlasMath.is_valid_year(start) or not AtlasMath.is_valid_year(end):
		errors.append("%s: %s date_range uses an invalid year (%d..%d)" % [pack_name, owner, start, end])
	elif start > end:
		errors.append("%s: %s date_range starts after it ends (%d..%d)" % [pack_name, owner, start, end])
	if not range_data.has("basis"):
		warnings.append("%s: %s date_range has no basis (estimate, terminus ante quem, ...)" % [pack_name, owner])


func _validate_location(pack_name: String, owner: String, location: Variant) -> void:
	if not (location is Dictionary):
		errors.append("%s: %s has no location" % [pack_name, owner])
		return
	var lat := float(location.get("lat", 999.0))
	var lon := float(location.get("lon", 999.0))
	if lat < -90.0 or lat > 90.0:
		errors.append("%s: %s latitude %f is out of range" % [pack_name, owner, lat])
	if lon < -180.0 or lon > 180.0:
		errors.append("%s: %s longitude %f is out of range" % [pack_name, owner, lon])
	if float(location.get("precision_km", 0.0)) <= 0.0:
		errors.append("%s: %s must state location precision_km" % [pack_name, owner])
	if not location.has("status"):
		warnings.append("%s: %s location has no status (approximate, documented, ...)" % [pack_name, owner])


func _validate_exhibit(
	pack_name: String,
	exhibit: Variant,
	exhibit_ids: Dictionary,
	media_ids: Dictionary,
	claim_ids: Dictionary,
	evidence_ids: Dictionary,
	hotspot_ids: Dictionary,
	route_ids: Dictionary,
	passage_ids: Dictionary,
	preset_ids: Dictionary,
	source_ids: Dictionary,
	study_ids: Dictionary,
	all_place_ids: Dictionary,
	theme_ids: Dictionary,
	region_ids: Dictionary,
	declares_themes: bool,
	declares_regions: bool,
	lab_activity_ids: Dictionary,
	pack_ids: Dictionary
) -> void:
	if not (exhibit is Dictionary):
		errors.append("%s: exhibit entry is not an object" % pack_name)
		return
	var id := _check_id("exhibit", exhibit, exhibit_ids, pack_name)
	for key in ["title", "theme", "region", "summary"]:
		if str(exhibit.get(key, "")).strip_edges().is_empty():
			errors.append("%s: exhibit '%s' has no '%s'" % [pack_name, id, key])
	var theme := str((exhibit as Dictionary).get("theme", ""))
	if not theme.is_empty() and not theme_ids.has(theme):
		if declares_themes:
			errors.append("%s: exhibit '%s' names unknown theme '%s'" % [pack_name, id, theme])
		else:
			warnings.append("%s: exhibit '%s' names theme '%s', which no pack declares" % [pack_name, id, theme])
	var region := str((exhibit as Dictionary).get("region", ""))
	if not region.is_empty() and not region_ids.has(region):
		if declares_regions:
			errors.append("%s: exhibit '%s' names unknown region '%s'" % [pack_name, id, region])
		else:
			warnings.append("%s: exhibit '%s' names region '%s', which no pack declares" % [pack_name, id, region])
	_validate_date_range(pack_name, "exhibit '%s'" % id, exhibit.get("date_range"))
	_validate_location(pack_name, "exhibit '%s'" % id, exhibit.get("location"))
	if not exhibit.has("claims") or not (exhibit.get("claims") is Array) or exhibit.get("claims", []).is_empty():
		errors.append("%s: exhibit '%s' has no claims" % [pack_name, id])

	for claim in exhibit.get("claims", []):
		if not (claim is Dictionary):
			errors.append("%s: exhibit '%s' has a claim that is not an object" % [pack_name, id])
			continue
		var claim_id := _check_id("claim", claim, claim_ids, pack_name)
		var owner := "claim '%s'" % claim_id
		if str(claim.get("text", "")).strip_edges().is_empty():
			errors.append("%s: %s has no text" % [pack_name, owner])
		var claim_type := str(claim.get("claim_type", ""))
		if not CLAIM_TYPES.has(claim_type):
			errors.append("%s: %s claim_type '%s' is not one of %s" % [pack_name, owner, claim_type, CLAIM_TYPES])
		if not CONFIDENCE_LEVELS.has(str(claim.get("confidence", ""))):
			errors.append("%s: %s confidence must be one of %s" % [pack_name, owner, CONFIDENCE_LEVELS])
		var claim_sources: Variant = claim.get("source_ids", [])
		if not (claim_sources is Array) or claim_sources.is_empty():
			errors.append("%s: %s has no source_ids" % [pack_name, owner])
		else:
			for source_id in claim_sources:
				if not source_ids.has(str(source_id)):
					errors.append("%s: %s cites unknown source '%s'" % [pack_name, owner, source_id])
		if str(claim.get("locator", "")).strip_edges().is_empty():
			warnings.append("%s: %s has no locator (page, figure, table or record id)" % [pack_name, owner])
		_validate_date_range(pack_name, owner, claim.get("date_range"), false)
		var competing: Variant = claim.get("competing", [])
		if not (competing is Array):
			errors.append("%s: %s competing must be a list" % [pack_name, owner])
		elif str(claim.get("confidence", "")) in ["low", "uncertain"] and competing.is_empty():
			warnings.append("%s: %s is low confidence but lists no competing interpretation" % [pack_name, owner])

	for item in exhibit.get("evidence", []):
		if not (item is Dictionary):
			errors.append("%s: exhibit '%s' has evidence that is not an object" % [pack_name, id])
			continue
		var evidence_id := _check_id("evidence", item, evidence_ids, pack_name)
		var owner := "evidence '%s'" % evidence_id
		if not EVIDENCE_KINDS.has(str(item.get("kind", ""))):
			errors.append("%s: %s kind must be one of %s" % [pack_name, owner, EVIDENCE_KINDS])
		for source_id in item.get("source_ids", []):
			if not source_ids.has(str(source_id)):
				errors.append("%s: %s cites unknown source '%s'" % [pack_name, owner, source_id])
		if not (item.get("source_ids", []) is Array) or item.get("source_ids", []).is_empty():
			warnings.append("%s: %s has no source_ids" % [pack_name, owner])
		_validate_date_range(pack_name, owner, item.get("date_range"))
		if item.has("location"):
			_validate_location(pack_name, owner, item.get("location"))

	for media in exhibit.get("media", []):
		if not (media is Dictionary):
			errors.append("%s: exhibit '%s' has media that is not an object" % [pack_name, id])
			continue
		var media_id := _check_id("media", media, media_ids, pack_name)
		var owner := "media '%s'" % media_id
		if not MEDIA_KINDS.has(str(media.get("kind", ""))):
			errors.append("%s: %s kind must be one of %s" % [pack_name, owner, MEDIA_KINDS])
		for key in ["title", "credit", "rights", "source_url", "catalog_id"]:
			if str(media.get(key, "")).strip_edges().is_empty():
				errors.append("%s: %s has no '%s'" % [pack_name, owner, key])
		var file_path := str(media.get("file", ""))
		if file_path.is_empty():
			errors.append("%s: %s has no file" % [pack_name, owner])
		elif not FileAccess.file_exists(file_path):
			errors.append("%s: %s file does not exist: %s" % [pack_name, owner, file_path])
		if not (media.get("hotspots", []) is Array):
			errors.append("%s: %s hotspots must be a list" % [pack_name, owner])
		for hotspot in media.get("hotspots", []):
			if not (hotspot is Dictionary):
				errors.append("%s: %s has a hotspot that is not an object" % [pack_name, owner])
				continue
			_check_id("hotspot", hotspot, hotspot_ids, pack_name)
			var pos: Variant = hotspot.get("pos", [])
			if not (pos is Array) or pos.size() != 2:
				errors.append("%s: hotspot '%s' needs pos [x, y] in 0..1" % [pack_name, hotspot.get("id", "?")])
			else:
				var hx := float(pos[0])
				var hy := float(pos[1])
				if hx < 0.0 or hx > 1.0 or hy < 0.0 or hy > 1.0:
					errors.append("%s: hotspot '%s' pos must be inside 0..1" % [pack_name, hotspot.get("id", "?")])
			if str(hotspot.get("text", "")).strip_edges().is_empty():
				errors.append("%s: hotspot '%s' has no text" % [pack_name, hotspot.get("id", "?")])
			if not CLAIM_TYPES.has(str(hotspot.get("claim_type", ""))):
				errors.append("%s: hotspot '%s' claim_type '%s' is invalid" % [pack_name, hotspot.get("id", "?"), hotspot.get("claim_type", "")])

	for passage in exhibit.get("passages", []):
		if not (passage is Dictionary):
			errors.append("%s: exhibit '%s' has a passage that is not an object" % [pack_name, id])
			continue
		var passage_key := _check_id("passage", passage, passage_ids, pack_name)
		var passage_id := "passage '%s'" % (passage_key if not passage_key.is_empty() else "?")
		if not source_ids.has(str(passage.get("source_id", ""))):
			errors.append("%s: %s cites unknown source '%s'" % [pack_name, passage_id, passage.get("source_id", "")])
		if str(passage.get("text", "")).strip_edges().is_empty():
			errors.append("%s: %s has no text" % [pack_name, passage_id])
		if not bool(passage.get("approved", false)):
			warnings.append("%s: %s is not marked approved, so the guide will not see it" % [pack_name, passage_id])

	for gap in exhibit.get("gaps", []):
		if not (gap is Dictionary) or str(gap.get("title", "")).strip_edges().is_empty():
			errors.append("%s: exhibit '%s' has a gap entry without a title" % [pack_name, id])

	var tour: Variant = exhibit.get("tour", {})
	if tour is Dictionary and not (tour as Dictionary).is_empty():
		var steps: Variant = (tour as Dictionary).get("steps", [])
		if not (steps is Array) or (steps as Array).is_empty():
			errors.append("%s: exhibit '%s' tour has no steps" % [pack_name, id])
		else:
			var step_ids := {}
			for step in steps:
				if not (step is Dictionary):
					errors.append("%s: exhibit '%s' tour has a step that is not an object" % [pack_name, id])
					continue
				var step_route := str((step as Dictionary).get("route", ""))
				if not TOUR_ROUTES.has(step_route):
					errors.append("%s: tour step '%s' has route '%s'" % [pack_name, (step as Dictionary).get("id", "?"), step_route])
				if str((step as Dictionary).get("caption", "")).strip_edges().is_empty():
					errors.append("%s: tour step '%s' has no caption" % [pack_name, (step as Dictionary).get("id", "?")])
				var step_id := str((step as Dictionary).get("id", ""))
				if step_id.is_empty():
					errors.append("%s: exhibit '%s' has a tour step with no id" % [pack_name, id])
				elif step_ids.has(step_id):
					errors.append("%s: duplicate tour step id '%s'" % [pack_name, step_id])
				step_ids[step_id] = true
			_validate_tour_choices(pack_name, id, steps, step_ids)

	_validate_routes(pack_name, id, exhibit.get("routes", []), route_ids)
	_validate_related_sites(pack_name, id, exhibit.get("related_sites", []), all_place_ids, pack_ids)
	_validate_lab_presets(pack_name, id, exhibit.get("lab_presets", []), preset_ids)

	for study_id in exhibit.get("study_ids", []):
		if not study_ids.has(str(study_id)):
			errors.append("%s: exhibit '%s' references unknown study '%s'" % [pack_name, id, study_id])
	for place_id in exhibit.get("place_ids", []):
		if not all_place_ids.has(str(place_id)):
			warnings.append("%s: exhibit '%s' references unknown place '%s'" % [pack_name, id, place_id])
	if not lab_activity_ids.is_empty() and not str(exhibit.get("lab_activity", "")).is_empty():
		if not lab_activity_ids.has(str(exhibit["lab_activity"])):
			errors.append("%s: exhibit '%s' references unknown lab activity '%s'" % [pack_name, id, exhibit["lab_activity"]])
	if not exhibit.has("boundary_note"):
		warnings.append("%s: exhibit '%s' does not describe how its boundaries were drawn" % [pack_name, id])


func _collect_pack_ids(packs: Array) -> Dictionary:
	var ids := {}
	for pack in packs:
		if pack is Dictionary:
			var pack_id := str((pack as Dictionary).get("pack_id", ""))
			if not pack_id.is_empty():
				ids[pack_id] = true
	return ids


## Pack-level metadata: schema version, region, era, author, licence and
## dependencies. Only schema_version and dependency targets are required; the
## rest are warnings, so an older pack still loads.
func _validate_pack_meta(pack_name: String, pack: Dictionary, pack_ids: Dictionary) -> void:
	# The pack id names a file under user://packs when a pack is imported, so it
	# gets the same id rule as every other id. A traversal id must not load.
	var pack_id := str(pack.get("pack_id", ""))
	if not pack_id.is_empty():
		var id_pattern := RegEx.new()
		id_pattern.compile(ID_PATTERN)
		if id_pattern.search(pack_id) == null:
			errors.append("%s: pack_id '%s' is not lowercase snake_case" % [pack_name, pack_id])
	if not pack.has("schema_version"):
		warnings.append("%s: no schema_version; assuming 1" % pack_name)
	elif int(pack.get("schema_version", 0)) < 1:
		errors.append("%s: schema_version must be 1 or higher" % pack_name)
	for key in ["region", "author", "license"]:
		if str(pack.get(key, "")).strip_edges().is_empty():
			warnings.append("%s: pack metadata has no '%s'" % [pack_name, key])
	if pack.has("era_range"):
		_validate_date_range(pack_name, "pack era_range", pack.get("era_range"), false)
	var dependencies: Variant = pack.get("dependencies", [])
	if not (dependencies is Array):
		errors.append("%s: dependencies must be a list of pack ids" % pack_name)
	else:
		for dependency in dependencies:
			if not pack_ids.has(str(dependency)):
				warnings.append("%s: dependency '%s' is not loaded; cross-pack links to it stay unresolved" % [pack_name, dependency])


func _validate_tour_choices(pack_name: String, exhibit_id: String, steps: Array, step_ids: Dictionary) -> void:
	for step in steps:
		if not (step is Dictionary):
			continue
		var step_dict: Dictionary = step
		var choices: Variant = step_dict.get("choices", [])
		if not (choices is Array):
			errors.append("%s: tour step '%s' choices must be a list" % [pack_name, step_dict.get("id", "?")])
			continue
		if choices.is_empty():
			continue
		if choices.size() > 4:
			warnings.append("%s: tour step '%s' offers more than four choices" % [pack_name, step_dict.get("id", "?")])
		for choice in choices:
			if not (choice is Dictionary):
				errors.append("%s: tour step '%s' has a choice that is not an object" % [pack_name, step_dict.get("id", "?")])
				continue
			if str((choice as Dictionary).get("label", "")).strip_edges().is_empty():
				errors.append("%s: tour step '%s' has a choice with no label" % [pack_name, step_dict.get("id", "?")])
			var target := str((choice as Dictionary).get("goto_step_id", ""))
			if target.is_empty():
				errors.append("%s: tour step '%s' has a choice with no goto_step_id" % [pack_name, step_dict.get("id", "?")])
			elif not step_ids.has(target):
				errors.append("%s: tour step '%s' branches to unknown step '%s'" % [pack_name, step_dict.get("id", "?"), target])


func _validate_routes(pack_name: String, exhibit_id: String, routes: Variant, route_ids: Dictionary) -> void:
	if not (routes is Array):
		errors.append("%s: exhibit '%s' routes must be a list" % [pack_name, exhibit_id])
		return
	for route in routes:
		if not (route is Dictionary):
			errors.append("%s: exhibit '%s' has a route that is not an object" % [pack_name, exhibit_id])
			continue
		var route_dict: Dictionary = route
		var route_id := _check_id("route", route_dict, route_ids, pack_name)
		var owner := "route '%s'" % route_id
		if str(route_dict.get("label", "")).strip_edges().is_empty():
			errors.append("%s: %s has no label" % [pack_name, owner])
		var kind := str(route_dict.get("kind", ""))
		if not ROUTE_KINDS.has(kind):
			errors.append("%s: %s kind '%s' must be one of %s" % [pack_name, owner, kind, ROUTE_KINDS])
		var points: Variant = route_dict.get("points", [])
		if not (points is Array) or (points as Array).size() < 2:
			errors.append("%s: %s needs at least two points" % [pack_name, owner])
		else:
			for point in points:
				if not (point is Array) or (point as Array).size() != 2:
					errors.append("%s: %s has a point that is not [lat, lon]" % [pack_name, owner])
					continue
				var lat := float((point as Array)[0])
				var lon := float((point as Array)[1])
				if lat < -90.0 or lat > 90.0 or lon < -180.0 or lon > 180.0:
					errors.append("%s: %s has a point outside the map (%f, %f)" % [pack_name, owner, lat, lon])
		_validate_date_range(pack_name, owner, route_dict.get("date_range"), false)


func _validate_related_sites(pack_name: String, exhibit_id: String, refs: Variant, all_place_ids: Dictionary, pack_ids: Dictionary) -> void:
	if not (refs is Array):
		errors.append("%s: exhibit '%s' related_sites must be a list" % [pack_name, exhibit_id])
		return
	for reference in refs:
		var text := str(reference).strip_edges()
		if text.is_empty():
			errors.append("%s: exhibit '%s' has an empty related_sites entry" % [pack_name, exhibit_id])
			continue
		var colon := text.find(":")
		if colon > 0:
			var target_pack := text.substr(0, colon)
			if not pack_ids.has(target_pack):
				warnings.append("%s: related site '%s' names a pack that is not loaded" % [pack_name, text])
				continue
			text = text.substr(colon + 1)
		if not all_place_ids.has(text):
			errors.append("%s: related site '%s' does not resolve to a place in any loaded pack" % [pack_name, reference])


func _validate_lab_presets(pack_name: String, exhibit_id: String, presets: Variant, preset_ids: Dictionary) -> void:
	if not (presets is Array):
		errors.append("%s: exhibit '%s' lab_presets must be a list" % [pack_name, exhibit_id])
		return
	for preset in presets:
		if not (preset is Dictionary):
			errors.append("%s: exhibit '%s' has a lab preset that is not an object" % [pack_name, exhibit_id])
			continue
		var preset_dict: Dictionary = preset
		var preset_id := _check_id("lab preset", preset_dict, preset_ids, pack_name)
		var owner := "lab preset '%s'" % preset_id
		if str(preset_dict.get("label", "")).strip_edges().is_empty():
			errors.append("%s: %s has no label" % [pack_name, owner])
		if not MODEL_IDS.has(str(preset_dict.get("model_id", ""))):
			errors.append("%s: %s model_id '%s' must be one of %s" % [pack_name, owner, preset_dict.get("model_id", ""), MODEL_IDS])
		if not (preset_dict.get("params", {}) is Dictionary):
			errors.append("%s: %s params must be an object" % [pack_name, owner])
		if int(preset_dict.get("seeds", 1)) < 1:
			warnings.append("%s: %s should sweep at least one seed" % [pack_name, owner])
