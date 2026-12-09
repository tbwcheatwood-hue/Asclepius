class_name CommandPalette
extends Control

## Ctrl+K: one search box over everything the app can do and show.
##
## It searches sites, exhibits, objects, routes, lab presets and app commands.
## It calls nothing directly: it emits what was chosen and the shell decides.
## The match is a fuzzy subsequence, so "nanmad" still finds Nan Madol.

signal chosen(kind: String, id: String, payload: Dictionary)
signal closed()

var db: ContentDB

var _dim: ColorRect
var _panel: PanelContainer
var _search: LineEdit
var _list: ItemList
var _hint: Label
var _entries: Array = []
var _filtered: Array = []


func setup(content: ContentDB) -> void:
	db = content
	_build()
	visible = false


func _build() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_STOP
	_dim = ColorRect.new()
	_dim.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_dim.color = Color(0.0, 0.0, 0.0, 0.55)
	_dim.mouse_filter = Control.MOUSE_FILTER_STOP
	_dim.gui_input.connect(func(event: InputEvent) -> void:
		if event is InputEventMouseButton and (event as InputEventMouseButton).pressed:
			close())
	add_child(_dim)

	_panel = PanelContainer.new()
	_panel.set_anchors_and_offsets_preset(Control.PRESET_CENTER_TOP)
	_panel.custom_minimum_size = Vector2(640, 0)
	_panel.offset_left = -320
	_panel.offset_right = 320
	_panel.offset_top = 96
	add_child(_panel)
	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", 8)
	_panel.add_child(column)

	_search = LineEdit.new()
	_search.placeholder_text = "Search sites, objects, routes, presets and commands"
	_search.text_changed.connect(func(_text: String) -> void: _refresh())
	_search.text_submitted.connect(func(_text: String) -> void: _choose_first())
	_search.gui_input.connect(_on_search_input)
	column.add_child(_search)

	_list = ItemList.new()
	_list.custom_minimum_size = Vector2(0, 340)
	_list.item_activated.connect(func(index: int) -> void: _choose(index))
	column.add_child(_list)

	_hint = AppTheme.caption("Type to filter. Up and down to move. Enter to open. Esc to close.")
	column.add_child(_hint)


func is_open() -> bool:
	return visible


func toggle() -> void:
	if visible:
		close()
	else:
		open()


func open() -> void:
	_refresh_entries()
	_search.text = ""
	_refresh()
	visible = true
	_search.grab_focus()
	_search.select_all()


func close() -> void:
	if not visible:
		return
	visible = false
	closed.emit()


## Every searchable record, in a stable order so the list does not jump about.
func _refresh_entries() -> void:
	_entries.clear()
	if db == null:
		return
	for command in [
		{"id": "globe", "label": "Go to the globe", "hint": "Command"},
		{"id": "map", "label": "Show the flat map", "hint": "Command"},
		{"id": "museum", "label": "Go to the gallery", "hint": "Command"},
		{"id": "lab", "label": "Go to the lab", "hint": "Command"},
		{"id": "guide", "label": "Open the guide", "hint": "Command"},
		{"id": "packs", "label": "Open the pack manager", "hint": "Command"},
		{"id": "tour", "label": "Start the scripted tour", "hint": "Command"},
		{"id": "contrast", "label": "Toggle high contrast", "hint": "Command"},
		{"id": "diagnostics", "label": "Toggle the performance HUD", "hint": "Command"},
		{"id": "sim_overlay", "label": "Toggle the simulation overlay on the globe", "hint": "Command"},
	]:
		_entries.append({"kind": "command", "id": str(command["id"]), "label": str(command["label"]),
			"hint": str(command["hint"]), "payload": {}})
	for place_id in db.place_ids():
		var place := db.get_place(str(place_id))
		_entries.append({"kind": "place", "id": str(place_id), "label": str(place.get("label", place_id)),
			"hint": "Site · %s" % str(place.get("region", place.get("pack_id", ""))), "payload": place})
	for exhibit_id in db.exhibit_ids():
		var exhibit := db.get_exhibit(str(exhibit_id))
		_entries.append({"kind": "exhibit", "id": str(exhibit_id), "label": str(exhibit.get("title", exhibit_id)),
			"hint": "Exhibit · %s" % str(exhibit.get("pack_id", "")), "payload": exhibit})
		for media in exhibit.get("media", []):
			_entries.append({"kind": "media", "id": str((media as Dictionary).get("id", "")),
				"label": str((media as Dictionary).get("title", "")), "hint": "Object",
				"payload": {"exhibit_id": str(exhibit_id), "media": media}})
		for route in exhibit.get("routes", []):
			_entries.append({"kind": "route", "id": str((route as Dictionary).get("id", "")),
				"label": str((route as Dictionary).get("label", "Route")), "hint": "Route",
				"payload": {"exhibit_id": str(exhibit_id)}})
		for preset in exhibit.get("lab_presets", []):
			_entries.append({"kind": "preset", "id": str((preset as Dictionary).get("id", "")),
				"label": str((preset as Dictionary).get("label", "Preset")), "hint": "Lab preset",
				"payload": preset})


func _refresh() -> void:
	var query := _search.text.strip_edges()
	var scored: Array = []
	for entry in _entries:
		var value := score(query, str(entry["label"]) + " " + str(entry["hint"]))
		if value >= 0:
			scored.append({"entry": entry, "score": value})
	scored.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		if int(a["score"]) == int(b["score"]):
			return str((a["entry"] as Dictionary)["label"]) < str((b["entry"] as Dictionary)["label"])
		return int(a["score"]) > int(b["score"]))
	_filtered.clear()
	_list.clear()
	var limit := mini(40, scored.size())
	for index in limit:
		var entry: Dictionary = scored[index]["entry"]
		_filtered.append(entry)
		_list.add_item("%s   —   %s" % [str(entry["label"]), str(entry["hint"])])
	if _filtered.is_empty():
		_hint.text = "Nothing matches those letters."
	else:
		_hint.text = "%d result(s). Enter opens the first. Esc closes." % _filtered.size()
		_list.select(0)


## Fuzzy match: -1 means no match. Letter order matters, closeness helps.
static func score(query: String, text: String) -> int:
	var needle := query.to_lower().strip_edges()
	var haystack := text.to_lower()
	if needle.is_empty():
		return 0
	if haystack.begins_with(needle):
		return 1000 - mini(500, haystack.length())
	var direct := haystack.find(needle)
	if direct >= 0:
		return 700 - mini(200, direct) - mini(100, haystack.length() / 8)
	var position := 0
	var gaps := 0
	for index in needle.length():
		var found := haystack.find(needle[index], position)
		if found < 0:
			return -1
		gaps += found - position
		position = found + 1
	return 300 - mini(250, gaps + haystack.length() / 12)


func _on_search_input(event: InputEvent) -> void:
	if not (event is InputEventKey) or not (event as InputEventKey).pressed:
		return
	var key := (event as InputEventKey).keycode
	if key == KEY_DOWN or key == KEY_UP:
		var count := _list.item_count
		if count == 0:
			return
		var next := _list.get_selected_items()
		var index := 0 if next.is_empty() else int(next[0])
		index = (index + 1) % count if key == KEY_DOWN else (index - 1 + count) % count
		_list.select(index)
		_list.ensure_current_is_visible()
		accept_event()
	elif key == KEY_ESCAPE:
		close()
		accept_event()


func _choose_first() -> void:
	if not _filtered.is_empty():
		_choose(0)


func _choose(index: int) -> void:
	if index < 0 or index >= _filtered.size():
		return
	var entry: Dictionary = _filtered[index]
	close()
	chosen.emit(str(entry["kind"]), str(entry["id"]), entry.get("payload", {}))
