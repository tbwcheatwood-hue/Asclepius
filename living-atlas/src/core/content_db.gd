class_name ContentDB
extends RefCounted

## Loads versioned exhibit packs, validates them, and exposes read-only lookup.
##
## Research records live here and nowhere else. Views ask this object for what
## they draw; they never build a claim or invent a source.
##
## Packs are discovered, not listed in code: every `*.json` file in
## `res://content` (shipped) and `user://packs` (imported by the learner) is a
## candidate. A pack that fails validation is reported with its own errors and
## the boot screen names the pack, so a learner can see which file is at fault.
##
## Only *active* packs are indexed. Toggling a pack in the pack manager rebuilds
## the indices and leaves every other object referring to this one instance.

const CONTENT_DIR := "res://content"
const USER_PACK_DIR := "user://packs"
const SCHEMA_VERSION := 1

var packs: Array = []
var all_packs: Array = []
var report: Dictionary = {}
var pack_index := {}
var sources := {}
var studies := {}
var places := {}
var exhibits := {}
var lab_activities := {}
var passages := {}
var routes := {}
var lab_presets := {}
var active_pack_ids: Array = []
var loaded := false
var discover_paths: Array = []

var _pack_by_id := {}


func default_dirs() -> Array:
	return [CONTENT_DIR, USER_PACK_DIR]


## Loads every pack from `dirs`. Returns the validation report.
func load_all(dirs: Array = []) -> Dictionary:
	var paths: Array = dirs if not dirs.is_empty() else default_dirs()
	packs.clear()
	all_packs.clear()
	sources.clear()
	studies.clear()
	places.clear()
	exhibits.clear()
	lab_activities.clear()
	passages.clear()
	routes.clear()
	lab_presets.clear()
	pack_index.clear()
	_pack_by_id.clear()
	discover_paths.clear()
	# A failed load must not leave the previous pack list reported as active.
	active_pack_ids.clear()
	report = {}
	loaded = false

	var load_errors: Array = []
	var warnings: Array = []
	var manifest: Array = []
	for dir_path in paths:
		var directory := str(dir_path)
		if not DirAccess.dir_exists_absolute(directory):
			continue
		var files := DirAccess.get_files_at(directory)
		files.sort()
		for file_name in files:
			if not file_name.ends_with(".json"):
				continue
			var path := directory.path_join(file_name)
			var text := FileAccess.get_file_as_string(path)
			if text.is_empty():
				load_errors.append("%s: file is empty or unreadable" % path)
				manifest.append({"path": path, "pack_id": "", "ok": false, "origin": _origin(directory)})
				continue
			var parsed: Variant = JSON.parse_string(text)
			if parsed == null or not (parsed is Dictionary):
				load_errors.append("%s: not a valid JSON object" % path)
				manifest.append({"path": path, "pack_id": "", "ok": false, "origin": _origin(directory)})
				continue
			var pack: Dictionary = parsed
			var pack_id := str(pack.get("pack_id", ""))
			if pack_id.is_empty():
				load_errors.append("%s: pack has no pack_id" % path)
				manifest.append({"path": path, "pack_id": "", "ok": false, "origin": _origin(directory)})
				continue
			if _pack_by_id.has(pack_id):
				warnings.append("%s: pack_id '%s' is already loaded from %s; the later file is ignored" % [
					path, pack_id, str(_pack_by_id[pack_id].get("path", ""))])
				manifest.append({"path": path, "pack_id": pack_id, "ok": false, "origin": _origin(directory)})
				continue
			pack["_path"] = path
			pack["_origin"] = _origin(directory)
			_pack_by_id[pack_id] = pack
			all_packs.append(pack)
			discover_paths.append(path)
			manifest.append({"path": path, "pack_id": pack_id, "ok": true, "origin": _origin(directory)})

	if all_packs.is_empty():
		report = {
			"ok": false,
			"errors": load_errors if not load_errors.is_empty() else ["no content packs found in %s" % str(paths)],
			"warnings": warnings,
			"error_count": load_errors.size(),
			"warning_count": warnings.size(),
			"packs": manifest,
			"discovered": all_packs.size(),
		}
		return report

	var validator := ContentValidator.new()
	var validation := validator.validate_packs(all_packs)
	var errors: Array = validation.get("errors", []).duplicate()
	errors.append_array(load_errors)
	warnings.append_array(validation.get("warnings", []))
	report = {
		"ok": errors.is_empty(),
		"errors": errors,
		"warnings": warnings,
		"error_count": errors.size(),
		"warning_count": warnings.size(),
		"packs": manifest,
		"discovered": all_packs.size(),
	}
	loaded = report.get("ok", false)
	pack_index = _build_pack_index()

	active_pack_ids = []
	for pack in all_packs:
		active_pack_ids.append(str(pack.get("pack_id", "")))
	if loaded:
		_build_indices()
	return report


func _origin(dir_path: String) -> String:
	return "shipped" if dir_path.begins_with("res://") else "imported"


func _build_pack_index() -> Dictionary:
	var index := {}
	for pack in all_packs:
		var pack_id := str(pack.get("pack_id", ""))
		var pack_errors: Array = []
		var pack_warnings: Array = []
		for error in report.get("errors", []):
			if str(error).begins_with(pack_id + ":") or str(error).contains("/" + pack_id + "."):
				pack_errors.append(str(error))
		for warning in report.get("warnings", []):
			if str(warning).begins_with(pack_id + ":"):
				pack_warnings.append(str(warning))
		var era: Dictionary = pack.get("era_range", {})
		index[pack_id] = {
			"pack_id": pack_id,
			"pack_version": str(pack.get("pack_version", "?")),
			"schema_version": int(pack.get("schema_version", 1)),
			"title": str(pack.get("title", pack_id)),
			"region": str(pack.get("region", "")),
			"era_range": {"start": int(era.get("start", 0)), "end": int(era.get("end", 0))} if not era.is_empty() else {},
			"author": str(pack.get("author", "")),
			"license": str(pack.get("license", "")),
			"dependencies": pack.get("dependencies", []),
			"path": str(pack.get("_path", "")),
			"origin": str(pack.get("_origin", "shipped")),
			"exhibit_ids": _exhibit_ids_in(pack),
			"errors": pack_errors,
			"warnings": pack_warnings,
			"ok": pack_errors.is_empty(),
		}
	return index


func _exhibit_ids_in(pack: Dictionary) -> Array:
	var ids: Array = []
	for exhibit in _as_list(pack.get("exhibits", [])):
		if exhibit is Dictionary:
			ids.append(str((exhibit as Dictionary).get("id", "")))
	ids.sort()
	return ids


## A pack is validated before it is indexed, but the indexer must still cope
## with a wrong container type instead of calling Dictionary methods on it.
static func _as_list(value: Variant) -> Array:
	return value if value is Array else []


## Rebuild every index from the active set. Cheap enough to run on a toggle.
func set_active_packs(ids: Array) -> void:
	var wanted: Array = []
	for id in ids:
		var pack_id := str(id)
		if _pack_by_id.has(pack_id) and not wanted.has(pack_id):
			wanted.append(pack_id)
	if wanted.is_empty():
		wanted = _pack_by_id.keys()
		wanted.sort()
	active_pack_ids = wanted
	if loaded:
		_build_indices()


func is_active(pack_id: String) -> bool:
	return active_pack_ids.has(pack_id)


func _build_indices() -> void:
	sources.clear()
	studies.clear()
	places.clear()
	exhibits.clear()
	lab_activities.clear()
	passages.clear()
	routes.clear()
	lab_presets.clear()
	packs.clear()
	for pack in all_packs:
		if not active_pack_ids.has(str(pack.get("pack_id", ""))):
			continue
		packs.append(pack)
		_index_pack(pack)


func _index_pack(pack: Dictionary) -> void:
	var pack_id := str(pack.get("pack_id", ""))
	for source in _as_list(pack.get("sources", [])):
		if source is Dictionary:
			sources[str((source as Dictionary).get("id", ""))] = source
	for study in _as_list(pack.get("studies", [])):
		if study is Dictionary:
			studies[str((study as Dictionary).get("id", ""))] = study
	for place in _as_list(pack.get("places", [])):
		if not (place is Dictionary):
			continue
		var place_data: Dictionary = (place as Dictionary).duplicate(true)
		place_data["pack_id"] = pack_id
		places[str(place.get("id", ""))] = place_data
	for exhibit in _as_list(pack.get("exhibits", [])):
		if not (exhibit is Dictionary):
			continue
		var exhibit_data: Dictionary = (exhibit as Dictionary).duplicate(true)
		exhibit_data["pack_id"] = pack_id
		exhibits[str(exhibit.get("id", ""))] = exhibit_data
		for passage in _as_list(exhibit.get("passages", [])):
			if not (passage is Dictionary):
				continue
			var passage_data: Dictionary = (passage as Dictionary).duplicate(true)
			passage_data["exhibit_id"] = str(exhibit.get("id", ""))
			passages[str(passage.get("id", ""))] = passage_data
		for route in _as_list(exhibit.get("routes", [])):
			if not (route is Dictionary):
				continue
			var route_data: Dictionary = (route as Dictionary).duplicate(true)
			route_data["pack_id"] = pack_id
			route_data["exhibit_id"] = str(exhibit.get("id", ""))
			routes[str(route.get("id", ""))] = route_data
		for preset in _as_list(exhibit.get("lab_presets", [])):
			if not (preset is Dictionary):
				continue
			var preset_data: Dictionary = (preset as Dictionary).duplicate(true)
			preset_data["pack_id"] = pack_id
			preset_data["exhibit_id"] = str(exhibit.get("id", ""))
			lab_presets[str(preset.get("id", ""))] = preset_data
	for activity in _as_list(pack.get("lab_activities", [])):
		if activity is Dictionary:
			lab_activities[str((activity as Dictionary).get("id", ""))] = activity


# --- lookups ----------------------------------------------------------------

func get_exhibit(exhibit_id: String) -> Dictionary:
	return exhibits.get(exhibit_id, {})


func get_claim(exhibit_id: String, claim_id: String) -> Dictionary:
	for claim in get_exhibit(exhibit_id).get("claims", []):
		if str(claim.get("id", "")) == claim_id:
			return claim
	return {}


func get_media(exhibit_id: String, media_id: String) -> Dictionary:
	for media in get_exhibit(exhibit_id).get("media", []):
		if str(media.get("id", "")) == media_id:
			return media
	return {}


func get_media_hotspot(media: Dictionary, hotspot_id: String) -> Dictionary:
	for hotspot in media.get("hotspots", []):
		if str(hotspot.get("id", "")) == hotspot_id:
			return hotspot
	return {}


func get_source(source_id: String) -> Dictionary:
	return sources.get(source_id, {})


func get_study(study_id: String) -> Dictionary:
	return studies.get(study_id, {})


func get_place(place_id: String) -> Dictionary:
	return places.get(place_id, {})


func get_lab_activity(activity_id: String) -> Dictionary:
	return lab_activities.get(activity_id, {})


func get_route(route_id: String) -> Dictionary:
	return routes.get(route_id, {})


func get_lab_preset(preset_id: String) -> Dictionary:
	return lab_presets.get(preset_id, {})


func get_pack_meta(pack_id: String) -> Dictionary:
	return pack_index.get(pack_id, {})


func active_pack_meta() -> Array:
	var result: Array = []
	for pack_id in active_pack_ids:
		var meta := get_pack_meta(pack_id)
		if not meta.is_empty():
			result.append(meta)
	return result


func sources_for_claim(claim: Dictionary) -> Array:
	var result: Array = []
	for source_id in claim.get("source_ids", []):
		var source := get_source(str(source_id))
		if not source.is_empty():
			result.append(source)
	return result


func claims_for_exhibit(exhibit_id: String) -> Array:
	return get_exhibit(exhibit_id).get("claims", [])


func exhibit_ids() -> Array:
	var ids: Array = exhibits.keys()
	ids.sort()
	return ids


func place_ids() -> Array:
	var ids: Array = places.keys()
	ids.sort()
	return ids


func route_ids() -> Array:
	var ids: Array = routes.keys()
	ids.sort()
	return ids


func preset_ids() -> Array:
	var ids: Array = lab_presets.keys()
	ids.sort()
	return ids


func exhibits_for_pack(pack_id: String) -> Array:
	return get_pack_meta(pack_id).get("exhibit_ids", [])


## Curator-approved reference passages for the guide, limited to the given
## claims. Only passages marked approved are ever returned.
func approved_passages(exhibit_id: String, claim_ids: Array, limit := 6) -> Array:
	var selected: Array = []
	var wanted := {}
	for claim_id in claim_ids:
		wanted[str(claim_id)] = true
	var exhibit := get_exhibit(exhibit_id)
	for passage in exhibit.get("passages", []):
		if not bool(passage.get("approved", false)):
			continue
		if not wanted.is_empty():
			var linked: Array = passage.get("claim_ids", [])
			var matches := false
			for claim_id in linked:
				if wanted.has(str(claim_id)):
					matches = true
					break
			if not matches:
				continue
		selected.append(passage)
		if selected.size() >= limit:
			break
	return selected


## True when a source id exists in this pack set. Used by the citation guard.
func has_source(source_id: String) -> bool:
	return sources.has(source_id)


## Resolves "pack_id:kind_id" (or a bare id) to {pack_id, id, kind, data}.
## Cross-pack references are soft: an unresolved one returns ok=false.
func resolve_ref(reference: String) -> Dictionary:
	var text := reference.strip_edges()
	if text.is_empty():
		return {"ok": false, "reason": "empty reference"}
	var pack_id := ""
	var local_id := text
	var colon := text.find(":")
	if colon > 0:
		pack_id = text.substr(0, colon)
		local_id = text.substr(colon + 1)
	if not pack_id.is_empty() and not active_pack_ids.has(pack_id):
		return {"ok": false, "reason": "pack %s is not active" % pack_id, "pack_id": pack_id}
	if places.has(local_id):
		var place := get_place(local_id)
		if pack_id.is_empty() or str(place.get("pack_id", "")) == pack_id:
			return {"ok": true, "pack_id": str(place.get("pack_id", "")), "id": local_id, "kind": "place", "data": place}
	if exhibits.has(local_id):
		return {"ok": true, "pack_id": str(get_exhibit(local_id).get("pack_id", "")), "id": local_id, "kind": "exhibit",
			"data": get_exhibit(local_id)}
	if routes.has(local_id):
		return {"ok": true, "pack_id": str(get_route(local_id).get("pack_id", "")), "id": local_id, "kind": "route",
			"data": get_route(local_id)}
	return {"ok": false, "reason": "no object with id %s" % local_id, "pack_id": pack_id}


## Regions and themes are spread over packs now, so the timeline asks for the
## union instead of reading `packs[0]`.
func all_regions() -> Array:
	var seen := {}
	var result: Array = []
	for pack in packs:
		for region in pack.get("regions", []):
			var id := str(region.get("id", ""))
			if not id.is_empty() and not seen.has(id):
				seen[id] = true
				result.append({"id": id, "label": str(region.get("label", id)), "pack_id": str(pack.get("pack_id", ""))})
	result.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return str(a["id"]) < str(b["id"]))
	return result


func all_themes() -> Array:
	var seen := {}
	var result: Array = []
	for pack in packs:
		for theme in pack.get("themes", []):
			var id := str(theme.get("id", ""))
			if not id.is_empty() and not seen.has(id):
				seen[id] = true
				result.append({"id": id, "label": str(theme.get("label", id)), "pack_id": str(pack.get("pack_id", ""))})
	result.sort_custom(func(a: Dictionary, b: Dictionary) -> bool: return str(a["id"]) < str(b["id"]))
	return result


## Every object the command palette can jump to.
func search_entries() -> Array:
	var entries: Array = []
	for exhibit_id in exhibit_ids():
		var exhibit := get_exhibit(str(exhibit_id))
		entries.append({
			"label": str(exhibit.get("title", exhibit_id)),
			"kind": "exhibit",
			"id": str(exhibit_id),
			"pack_id": str(exhibit.get("pack_id", "")),
			"detail": str(exhibit.get("region", "")),
		})
	for place_id in place_ids():
		var place := get_place(str(place_id))
		entries.append({
			"label": str(place.get("label", place_id)),
			"kind": "place",
			"id": str(place_id),
			"pack_id": str(place.get("pack_id", "")),
			"detail": "%s, %s" % [str(place.get("region", "")), str(place.get("pack_id", ""))],
		})
	for route_id in route_ids():
		var route := get_route(str(route_id))
		entries.append({
			"label": str(route.get("label", route_id)),
			"kind": "route",
			"id": str(route_id),
			"pack_id": str(route.get("pack_id", "")),
			"detail": "%s route" % str(route.get("kind", "")),
		})
	for preset_id in preset_ids():
		var preset := get_lab_preset(str(preset_id))
		entries.append({
			"label": str(preset.get("label", preset_id)),
			"kind": "preset",
			"id": str(preset_id),
			"pack_id": str(preset.get("pack_id", "")),
			"detail": "lab preset, %s" % str(preset.get("model_id", "")),
		})
	for exhibit_id in exhibit_ids():
		var tour: Dictionary = get_exhibit(str(exhibit_id)).get("tour", {})
		if tour.is_empty():
			continue
		entries.append({
			"label": str(tour.get("title", "tour")),
			"kind": "tour",
			"id": str(exhibit_id),
			"pack_id": str(get_exhibit(str(exhibit_id)).get("pack_id", "")),
			"detail": "guided tour, %d steps" % (tour.get("steps", []) as Array).size(),
		})
	return entries


# --- importing ---------------------------------------------------------------

## Copies a pack file into user://packs after it passes validation on its own.
## Returns {ok: bool, message: String, pack_id: String}.
func import_pack(source_path: String) -> Dictionary:
	if not FileAccess.file_exists(source_path):
		return {"ok": false, "message": "no file at %s" % source_path, "pack_id": ""}
	var text := FileAccess.get_file_as_string(source_path)
	if text.is_empty():
		return {"ok": false, "message": "the file is empty", "pack_id": ""}
	var parsed: Variant = JSON.parse_string(text)
	if not (parsed is Dictionary):
		return {"ok": false, "message": "the file is not a JSON object", "pack_id": ""}
	var pack: Dictionary = parsed
	var pack_id := str(pack.get("pack_id", ""))
	if pack_id.is_empty():
		return {"ok": false, "message": "the pack has no pack_id", "pack_id": ""}
	# The id becomes a file name under user://packs, so refuse anything that is
	# not a plain snake_case token before the path is built.
	if not is_safe_pack_id(pack_id):
		return {"ok": false, "message": "the pack id must use only lowercase letters, digits and underscores", "pack_id": pack_id}
	if _pack_by_id.has(pack_id):
		return {"ok": false, "message": "a pack with id '%s' is already loaded" % pack_id, "pack_id": pack_id}
	var validation := ContentValidator.new().validate_packs([pack])
	if not bool(validation.get("ok", false)):
		var first := str((validation.get("errors", []) as Array)[0]) if not (validation.get("errors", []) as Array).is_empty() else "unknown error"
		return {"ok": false, "message": first, "pack_id": pack_id}
	var make_error := DirAccess.make_dir_recursive_absolute(USER_PACK_DIR)
	if make_error != OK and make_error != ERR_ALREADY_EXISTS:
		return {"ok": false, "message": "could not create %s (%s)" % [USER_PACK_DIR, error_string(make_error)], "pack_id": pack_id}
	var target := USER_PACK_DIR.path_join("%s.json" % pack_id)
	var file := FileAccess.open(target, FileAccess.WRITE)
	if file == null:
		return {"ok": false, "message": "could not write %s" % target, "pack_id": pack_id}
	file.store_string(text)
	file.close()
	return {"ok": true, "message": "imported %s to %s" % [pack_id, target], "pack_id": pack_id}


## A pack id is used as a file name under user://packs. Only a plain snake_case
## token is safe there.
static func is_safe_pack_id(pack_id: String) -> bool:
	if pack_id.is_empty():
		return false
	var pattern := RegEx.new()
	pattern.compile("^[a-z0-9][a-z0-9_]*$")
	return pattern.search(pack_id) != null


func remove_user_pack(pack_id: String) -> Dictionary:
	var meta := get_pack_meta(pack_id)
	if meta.is_empty() or str(meta.get("origin", "")) != "imported":
		return {"ok": false, "message": "only imported packs can be removed"}
	var path := str(meta.get("path", ""))
	if path.is_empty():
		return {"ok": false, "message": "no file path for %s" % pack_id}
	var error := DirAccess.remove_absolute(path)
	if error != OK:
		return {"ok": false, "message": "could not remove %s (%s)" % [path, error_string(error)]}
	return {"ok": true, "message": "removed %s" % path}
