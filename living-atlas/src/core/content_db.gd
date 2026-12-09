class_name ContentDB
extends RefCounted

## Loads versioned exhibit packs, validates them, and exposes read-only lookup.
##
## Research records live here and nowhere else. Views ask this object for what
## they draw; they never build a claim or invent a source.

const CONTENT_DIR := "res://content"

var packs: Array = []
var report: Dictionary = {}
var sources := {}
var studies := {}
var places := {}
var exhibits := {}
var lab_activities := {}
var passages := {}
var loaded := false


func load_all(dir_path := CONTENT_DIR) -> Dictionary:
	packs.clear()
	sources.clear()
	studies.clear()
	places.clear()
	exhibits.clear()
	lab_activities.clear()
	passages.clear()
	report = {}

	var files := DirAccess.get_files_at(dir_path)
	if files.is_empty():
		report = {"ok": false, "errors": ["no content packs found in %s" % dir_path], "warnings": []}
		loaded = false
		return report
	files.sort()

	for file_name in files:
		if not file_name.ends_with(".json"):
			continue
		var path := dir_path.path_join(file_name)
		var text := FileAccess.get_file_as_string(path)
		if text.is_empty():
			report = {"ok": false, "errors": ["%s is empty or unreadable" % file_name], "warnings": []}
			loaded = false
			return report
		var parsed: Variant = JSON.parse_string(text)
		if parsed == null or not (parsed is Dictionary):
			report = {"ok": false, "errors": ["%s is not valid JSON" % file_name], "warnings": []}
			loaded = false
			return report
		packs.append(parsed)

	var validator := ContentValidator.new()
	report = validator.validate_packs(packs)
	loaded = report.get("ok", false)
	if loaded:
		_build_indices()
	return report


func _build_indices() -> void:
	for pack in packs:
		for source in pack.get("sources", []):
			sources[str(source["id"])] = source
		for study in pack.get("studies", []):
			studies[str(study["id"])] = study
		for place in pack.get("places", []):
			places[str(place["id"])] = place
		for exhibit in pack.get("exhibits", []):
			exhibits[str(exhibit["id"])] = exhibit
			for passage in exhibit.get("passages", []):
				passages[str(passage["id"])] = passage
		for activity in pack.get("lab_activities", []):
			lab_activities[str(activity["id"])] = activity


func get_exhibit(exhibit_id: String) -> Dictionary:
	return exhibits.get(exhibit_id, {})


func get_claim(exhibit_id: String, claim_id: String) -> Dictionary:
	for claim in get_exhibit(exhibit_id).get("claims", []):
		if str(claim["id"]) == claim_id:
			return claim
	return {}


func get_media(exhibit_id: String, media_id: String) -> Dictionary:
	for media in get_exhibit(exhibit_id).get("media", []):
		if str(media["id"]) == media_id:
			return media
	return {}


func get_media_hotspot(media: Dictionary, hotspot_id: String) -> Dictionary:
	for hotspot in media.get("hotspots", []):
		if str(hotspot["id"]) == hotspot_id:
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
