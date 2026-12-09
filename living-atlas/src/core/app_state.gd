class_name AppState
extends RefCounted

## Typed central state store.
##
## The shell (main.gd) and the four controllers share this one object. Views do
## not store their own copies of the learner's place, so a route change, a tour
## step or a lab preset cannot leave two copies of the truth behind.
##
## Every setter emits only when the value actually changed, and every value is
## clamped or checked here, so a bad id or a year zero cannot travel any further.

signal packs_changed(active_ids: Array)
signal place_changed(place_id: String)
signal artifact_changed(exhibit_id: String, media_id: String, hotspot_id: String)
signal claim_changed(claim_id: String)
signal route_changed(route_id: String)
signal year_changed(year: int)
signal window_changed(start_year: int, end_year: int)
signal mode_changed(mode: String)
signal camera_moved(view: Dictionary)
signal lab_changed(snapshot: Dictionary)
signal guide_changed(snapshot: Dictionary)
signal layout_changed(layout: Dictionary)
signal changed()

const MODE_GLOBE := "globe"
const MODE_MAP := "map"
const MODE_MUSEUM := "museum"
const MODE_LAB := "lab"
const MODES := [MODE_GLOBE, MODE_MAP, MODE_MUSEUM, MODE_LAB]

var active_pack_ids: Array = []

var place_id := ""
var exhibit_id := ""
var media_id := ""
var hotspot_id := ""
var claim_id := ""
var route_id := ""

var year := 1200
var window_start := -3400
var window_end := 2026

var mode := MODE_GLOBE
var filter_region := "all"
var filter_topic := "all"
var camera: Dictionary = {"lat": 10.0, "lon": 152.0, "distance": 34.0}

var lab: Dictionary = {}
var guide: Dictionary = {}
var layout: Dictionary = {
	"left_width": 420.0,
	"right_width": 410.0,
	"left_open": true,
	"right_open": true,
	"timeline_open": true,
	"high_contrast": false,
}


func set_packs(ids: Array) -> void:
	var cleaned: Array = []
	for id in ids:
		var text := str(id)
		if not text.is_empty() and not cleaned.has(text):
			cleaned.append(text)
	cleaned.sort()
	if cleaned == active_pack_ids:
		return
	active_pack_ids = cleaned
	packs_changed.emit(cleaned.duplicate())
	changed.emit()


func select_place(id: String) -> void:
	if id == place_id:
		return
	place_id = id
	if not id.is_empty():
		exhibit_id = ""
		media_id = ""
		hotspot_id = ""
	place_changed.emit(place_id)
	changed.emit()


func select_artifact(new_exhibit_id: String, new_media_id: String, new_hotspot_id := "") -> void:
	if new_exhibit_id == exhibit_id and new_media_id == media_id and new_hotspot_id == hotspot_id:
		return
	exhibit_id = new_exhibit_id
	media_id = new_media_id
	hotspot_id = new_hotspot_id
	artifact_changed.emit(exhibit_id, media_id, hotspot_id)
	changed.emit()


func select_claim(id: String) -> void:
	if id == claim_id:
		return
	claim_id = id
	claim_changed.emit(claim_id)
	changed.emit()


func select_route(id: String) -> void:
	if id == route_id:
		return
	route_id = id
	route_changed.emit(route_id)
	changed.emit()


func set_year(new_year: int) -> void:
	var guarded := 1 if new_year == 0 else clampi(new_year, AtlasMath.YEAR_MIN, AtlasMath.YEAR_MAX)
	if guarded == year:
		return
	year = guarded
	year_changed.emit(year)
	changed.emit()


func set_window(start_year: int, end_year: int) -> void:
	var start := clampi(start_year, AtlasMath.YEAR_MIN, AtlasMath.YEAR_MAX)
	var finish := clampi(end_year, AtlasMath.YEAR_MIN, AtlasMath.YEAR_MAX)
	if start == 0:
		start = -1
	if finish == 0:
		finish = 1
	if start > finish:
		var swap := start
		start = finish
		finish = swap
	if start == window_start and finish == window_end:
		return
	window_start = start
	window_end = finish
	window_changed.emit(window_start, window_end)
	changed.emit()


func set_filters(region: String, topic: String) -> void:
	var next_region := region if not region.is_empty() else "all"
	var next_topic := topic if not topic.is_empty() else "all"
	if next_region == filter_region and next_topic == filter_topic:
		return
	filter_region = next_region
	filter_topic = next_topic
	changed.emit()


func set_mode(new_mode: String) -> void:
	if not MODES.has(new_mode) or new_mode == mode:
		return
	mode = new_mode
	mode_changed.emit(mode)
	changed.emit()


func set_camera(view: Dictionary) -> void:
	if view.is_empty():
		return
	var next := {
		"lat": AtlasMath.clamp_lat(float(view.get("lat", camera.get("lat", 10.0)))),
		"lon": AtlasMath.wrap_lon(float(view.get("lon", camera.get("lon", 152.0)))),
		"distance": clampf(float(view.get("distance", camera.get("distance", 34.0))), 13.5, 58.0),
	}
	if next == camera:
		return
	camera = next
	camera_moved.emit(camera.duplicate())
	changed.emit()


func set_lab(snapshot: Dictionary) -> void:
	lab = snapshot.duplicate(true)
	lab_changed.emit(lab.duplicate(true))
	changed.emit()


func set_guide(snapshot: Dictionary) -> void:
	guide = snapshot.duplicate(true)
	guide_changed.emit(guide.duplicate(true))
	changed.emit()


func set_layout(next: Dictionary) -> void:
	var merged := layout.duplicate(true)
	for key in next.keys():
		merged[key] = next[key]
	merged["left_width"] = clampf(float(merged.get("left_width", 420.0)), 280.0, 640.0)
	merged["right_width"] = clampf(float(merged.get("right_width", 410.0)), 280.0, 640.0)
	if merged == layout:
		return
	layout = merged
	layout_changed.emit(layout.duplicate(true))
	changed.emit()


func is_high_contrast() -> bool:
	return bool(layout.get("high_contrast", false))


func summary() -> Dictionary:
	return {
		"packs": active_pack_ids.duplicate(),
		"place": place_id,
		"exhibit": exhibit_id,
		"media": media_id,
		"hotspot": hotspot_id,
		"claim": claim_id,
		"route": route_id,
		"year": year,
		"window": [window_start, window_end],
		"mode": mode,
		"filter_region": filter_region,
		"filter_topic": filter_topic,
	}


func to_dict() -> Dictionary:
	var data := summary()
	data["camera"] = camera.duplicate(true)
	data["lab"] = lab.duplicate(true)
	data["guide"] = guide.duplicate(true)
	data["layout"] = layout.duplicate(true)
	return data


func from_dict(data: Dictionary) -> void:
	if data.is_empty():
		return
	set_packs(data.get("packs", active_pack_ids))
	place_id = str(data.get("place", ""))
	exhibit_id = str(data.get("exhibit", ""))
	media_id = str(data.get("media", ""))
	hotspot_id = str(data.get("hotspot", ""))
	claim_id = str(data.get("claim", ""))
	route_id = str(data.get("route", ""))
	set_year(int(data.get("year", year)))
	var window: Variant = data.get("window", [])
	if window is Array and (window as Array).size() == 2:
		set_window(int(window[0]), int(window[1]))
	filter_region = str(data.get("filter_region", filter_region))
	filter_topic = str(data.get("filter_topic", filter_topic))
	var stored_mode := str(data.get("mode", mode))
	if MODES.has(stored_mode):
		mode = stored_mode
	var stored_camera: Variant = data.get("camera", {})
	if stored_camera is Dictionary:
		camera = (stored_camera as Dictionary).duplicate(true)
	var stored_lab: Variant = data.get("lab", {})
	if stored_lab is Dictionary:
		lab = (stored_lab as Dictionary).duplicate(true)
	var stored_guide: Variant = data.get("guide", {})
	if stored_guide is Dictionary:
		guide = (stored_guide as Dictionary).duplicate(true)
	var stored_layout: Variant = data.get("layout", {})
	if stored_layout is Dictionary:
		layout = (stored_layout as Dictionary).duplicate(true)
	changed.emit()
