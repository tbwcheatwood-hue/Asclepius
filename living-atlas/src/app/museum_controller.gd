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

var db: ContentDB
var state: AppState
var view: MuseumView
var panel: MuseumPanel

var _reduced_motion := false


func setup(content: ContentDB, app_state: AppState, museum_view: MuseumView, museum_panel: MuseumPanel) -> void:
	db = content
	state = app_state
	view = museum_view
	panel = museum_panel
	_wire()


func _wire() -> void:
	panel.hotspot_selected.connect(select_hotspot)
	panel.claim_selected.connect(func(claim_id: String) -> void: select_claim(claim_id))
	panel.back_requested.connect(func() -> void: back_requested.emit())
	panel.lab_requested.connect(func() -> void: lab_requested.emit())
	panel.reduced_motion_toggled.connect(set_reduced_motion)
	panel.open_url.connect(_open_url)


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
	if chosen.is_empty():
		view.set_media({})
		panel.show_media({})
		panel.show_exhibit(exhibit)
		state.select_artifact(exhibit_id, "", "")
		status_changed.emit("This exhibit has no cleared media. The claims are still readable.")
		return
	var media_id := str(chosen.get("id", ""))
	state.select_artifact(exhibit_id, media_id, state.hotspot_id)
	view.set_media(chosen)
	panel.show_media(chosen)
	panel.show_exhibit(exhibit)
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


func _open_url(url: String) -> void:
	if url.is_empty():
		return
	var error := OS.shell_open(url)
	if error != OK:
		status_changed.emit("Could not open a browser. The address is: %s" % url)
