class_name MuseumController
extends Node

## Owns the gallery route: the 3D inspection station, the readable panel and
## the movement between hotspots, claims and objects.
##
## It reports what changed through AppState. It does not build a claim and does
## not open a URL without the panel asking for it.

signal status_changed(text: String)
signal lab_requested()
signal back_requested()
signal simulate_requested(preset_id: String)

var db: ContentDB
var state: AppState
var view: MuseumView
var panel: MuseumPanel

var _reduced_motion := false
var _provenance := {}
var _scale_bar: ScaleBar
var _scale_bar_on := true


func setup(content: ContentDB, app_state: AppState, museum_view: MuseumView, museum_panel: MuseumPanel) -> void:
	db = content
	state = app_state
	view = museum_view
	panel = museum_panel
	_provenance = _load_provenance()
	_scale_bar = ScaleBar.new()
	panel.add_child(_scale_bar)
	_wire()


func _wire() -> void:
	panel.hotspot_selected.connect(select_hotspot)
	panel.claim_selected.connect(func(claim_id: String) -> void: select_claim(claim_id))
	panel.back_requested.connect(func() -> void: back_requested.emit())
	panel.lab_requested.connect(func() -> void: lab_requested.emit())
	panel.reduced_motion_toggled.connect(set_reduced_motion)
	panel.open_url.connect(_open_url)
	panel.image_selected.connect(select_image)
	panel.compare_selected.connect(compare_with)
	panel.scale_bar_toggled.connect(set_scale_bar)
	panel.simulate_requested.connect(func(preset_id: String) -> void: simulate_requested.emit(preset_id))


## Shows an exhibit's object, hotspots and claims in the gallery.
func prepare(exhibit_id: String) -> void:
	var exhibit := db.get_exhibit(exhibit_id)
	if exhibit.is_empty():
		return
	var media_list: Array = exhibit.get("media", [])
	state.select_artifact(exhibit_id, "", "")
	var chosen: Dictionary = {}
	if not media_list.is_empty():
		chosen = media_list[0]
		if not state.media_id.is_empty():
			var found := db.get_media(exhibit_id, state.media_id)
			if not found.is_empty():
				chosen = found
	panel.set_compare_options(_compare_options(exhibit_id))
	panel.show_compare([], [])
	if chosen.is_empty():
		view.set_media({})
		view.show_stage_label(str(exhibit.get("title", "")))
		panel.show_media({})
		panel.show_exhibit(exhibit)
		panel.set_images([], 0)
		panel.show_provenance({})
		state.select_artifact(exhibit_id, "", "")
		status_changed.emit("This exhibit has no cleared media, so the stage shows an empty plinth. The claims are still readable.")
		return
	view.show_stage_label("")
	var media_id := str(chosen.get("id", ""))
	state.select_artifact(exhibit_id, media_id, state.hotspot_id)
	view.set_media(chosen)
	panel.show_media(chosen)
	panel.show_exhibit(exhibit)
	panel.set_images(_images_for(chosen), 0)
	panel.show_provenance(_provenance_for(chosen))
	_update_scale_bar()
	panel.select_claim(state.claim_id, true)
	var hotspots: Array = chosen.get("hotspots", [])
	if not hotspots.is_empty():
		var wanted := state.hotspot_id
		var hotspot := db.get_media_hotspot(chosen, wanted)
		if hotspot.is_empty():
			hotspot = hotspots[0]
		_apply_hotspot(chosen, hotspot)


func select_hotspot(hotspot_id: String) -> void:
	var exhibit_id := state.exhibit_id
	var exhibit := db.get_exhibit(exhibit_id)
	for candidate in exhibit.get("media", []):
		var hotspot := db.get_media_hotspot(candidate, hotspot_id)
		if not hotspot.is_empty():
			state.select_artifact(exhibit_id, str(candidate.get("id", "")), hotspot_id)
			_apply_hotspot(candidate, hotspot)
			return
	status_changed.emit("No hotspot with id %s in this exhibit." % hotspot_id)


func _apply_hotspot(media: Dictionary, hotspot: Dictionary) -> void:
	if media.get("id", "") != state.media_id:
		state.select_artifact(state.exhibit_id, str(media.get("id", "")), str(hotspot.get("id", "")))
	panel.set_annotation(hotspot)
	if view.has_method("focus_hotspot"):
		view.call("focus_hotspot", str(hotspot.get("id", "")))
	var claims: Array = hotspot.get("claim_ids", [])
	if not claims.is_empty():
		select_claim(str(claims[0]))
	status_changed.emit("Hotspot %s: %s" % [str(hotspot.get("marker", "")), str(hotspot.get("title", ""))])


func select_claim(claim_id: String) -> void:
	state.select_claim(claim_id)
	panel.select_claim(claim_id, true)


func set_reduced_motion(enabled: bool) -> void:
	_reduced_motion = enabled
	view.set_reduced_motion(enabled)
	panel.set_reduced_motion_state(enabled)
	status_changed.emit("Reduced motion %s. The idle drift and the tour auto-advance follow it." % ("on" if enabled else "off"))


func reduced_motion() -> bool:
	return _reduced_motion


func current_media() -> Dictionary:
	return db.get_media(state.exhibit_id, state.media_id)


## Images of one object: media.images when a pack lists several views, else the
## single file with its own caption. Never a fabricated second view.
func _images_for(media: Dictionary) -> Array:
	var images: Array = media.get("images", [])
	if not images.is_empty():
		var result: Array = []
		for index in images.size():
			var entry: Dictionary = images[index]
			result.append({
				"file": str(entry.get("file", media.get("file", ""))),
				"label": str(entry.get("label", "View %d" % (index + 1))),
				"caption": str(entry.get("caption", "")),
			})
		return result
	return [{
		"file": str(media.get("file", "")),
		"label": "View 1",
		"caption": str(media.get("capture_note", "One image in this pack. A single photograph is one view, not the whole object.")),
	}]


func select_image(index: int) -> void:
	var media := current_media()
	var images := _images_for(media)
	if index < 0 or index >= images.size():
		return
	var variant: Dictionary = media.duplicate(true)
	variant["file"] = str((images[index] as Dictionary).get("file", ""))
	view.set_media(variant)
	panel.set_images(images, index)
	status_changed.emit("Showing view %d of %d." % [index + 1, images.size()])


func _load_provenance() -> Dictionary:
	if not FileAccess.file_exists("res://assets/provenance.json"):
		return {}
	var parsed: Variant = JSON.parse_string(FileAccess.get_file_as_string("res://assets/provenance.json"))
	return parsed if parsed is Dictionary else {}


## Finds the item-level record for a media file. The media field names the
## record as "assets/provenance.json#id"; the id is the last resort.
func _provenance_for(media: Dictionary) -> Dictionary:
	var reference := str(media.get("file_provenance", ""))
	var wanted := reference.substr(reference.find("#") + 1) if reference.contains("#") else ""
	var items: Array = _provenance.get("items", [])
	var file_path := str(media.get("file", ""))
	for item in items:
		if not wanted.is_empty() and str((item as Dictionary).get("id", "")) == wanted:
			return item
		if str((item as Dictionary).get("file", "")) == file_path:
			return item
	return {}


func _compare_options(current_exhibit_id: String) -> Array:
	var entries: Array = []
	for exhibit_id in db.exhibit_ids():
		if str(exhibit_id) == current_exhibit_id:
			continue
		entries.append({"id": str(exhibit_id), "label": str(db.get_exhibit(str(exhibit_id)).get("title", exhibit_id))})
	return entries


## Side-by-side facts for two exhibits: chronology, distance, region, materials
## and claims. Nothing is ranked.
func compare_with(other_exhibit_id: String) -> void:
	var first := db.get_exhibit(state.exhibit_id)
	var second := db.get_exhibit(other_exhibit_id)
	if first.is_empty() or second.is_empty():
		status_changed.emit("Cannot compare: one of the two exhibits is not loaded.")
		return
	var rows: Array = []
	rows.append({"label": "Date window", "values": [_range_text(first), _range_text(second)]})
	rows.append({"label": "Region", "values": [_pretty(first.get("region", "")), _pretty(second.get("region", ""))]})
	rows.append({"label": "Pack", "values": [str(first.get("pack_id", "")), str(second.get("pack_id", ""))]})
	var a: Dictionary = first.get("location", {})
	var b: Dictionary = second.get("location", {})
	rows.append({"label": "Great-circle distance", "values": ["%d km between the two centroids" % int(AtlasMath.great_circle_km(
		float(a.get("lat", 0.0)), float(a.get("lon", 0.0)), float(b.get("lat", 0.0)), float(b.get("lon", 0.0)))), ""]})
	rows.append({"label": "Claims", "values": ["%d claim(s)" % (first.get("claims", []) as Array).size(),
		"%d claim(s)" % (second.get("claims", []) as Array).size()]})
	var materials_a := _materials(first)
	var materials_b := _materials(second)
	rows.append({"label": "Stated materials", "values": [materials_a, materials_b]})
	var kinds_a := _claim_kinds(first)
	var kinds_b := _claim_kinds(second)
	rows.append({"label": "Claim types", "values": [kinds_a, kinds_b]})
	panel.show_compare(rows, [str(first.get("title", "")), str(second.get("title", ""))])
	status_changed.emit("Comparing %s with %s." % [str(first.get("title", "")), str(second.get("title", ""))])


func _range_text(exhibit: Dictionary) -> String:
	var range_data: Dictionary = exhibit.get("date_range", {})
	return AtlasMath.format_range(int(range_data.get("start", 0)), int(range_data.get("end", 0)))


func _pretty(value: Variant) -> String:
	return str(value).replace("_", " ")


func _materials(exhibit: Dictionary) -> String:
	var found: Array = []
	for media in exhibit.get("media", []):
		for hotspot in (media as Dictionary).get("hotspots", []):
			var text := str((hotspot as Dictionary).get("text", "")).to_lower()
			for material in ["wood", "stick", "copper", "tin", "clay", "stone", "silk", "paper", "bronze", "gold", "cotton", "wool"]:
				if text.contains(material) and not found.has(material):
					found.append(material)
	return ", ".join(found) if not found.is_empty() else "not stated"


func _claim_kinds(exhibit: Dictionary) -> String:
	var counts := {}
	for claim in exhibit.get("claims", []):
		var kind := str((claim as Dictionary).get("claim_type", ""))
		counts[kind] = int(counts.get(kind, 0)) + 1
	var parts := PackedStringArray()
	var keys: Array = counts.keys()
	keys.sort()
	for key in keys:
		parts.append("%s %d" % [str(key).replace("_", " "), int(counts[key])])
	return ", ".join(parts)


func set_scale_bar(enabled: bool) -> void:
	_scale_bar_on = enabled
	_update_scale_bar()


func _update_scale_bar() -> void:
	if _scale_bar == null:
		return
	var width := panel.size.x
	_scale_bar.set_measure(view.scale_bar_width_cm(maxf(400.0, width)), _scale_bar_on)


func _open_url(url: String) -> void:
	if url.is_empty():
		return
	var error := OS.shell_open(url)
	if error != OK:
		status_changed.emit("Could not open a browser. The address is: %s" % url)
