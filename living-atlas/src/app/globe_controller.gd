class_name GlobeController
extends Node

## Owns the globe route: the 3D view, the HUD cards beside it, the timeline
## filter and the camera commands.
##
## It reads from ContentDB and writes to AppState. It never opens the museum or
## the lab by itself: it reports what the learner chose, and the shell routes.

signal place_chosen(place_id: String)
signal exhibit_chosen(exhibit_id: String)
signal claim_chosen(claim_id: String)
signal route_requested(route_id: String)
signal status_changed(text: String)

var db: ContentDB
var state: AppState
var view: GlobeView
var timeline: TimelineBar

var _hud: Control
var _search: LineEdit
var _result_list: ItemList
var _selected_label: Label
var _selected_body: Label
var _claim_list: ItemList
var _claim_detail: RichTextLabel
var _claims_card: PanelContainer
var _search_card: PanelContainer
var _selected_card: PanelContainer
var _status_label: Label
var _bands: Array = []
var _results: Array = []
var _flat_map: FlatMap
var _map_button: Button
var _sim_button: Button
var _map_mode := false
var _points: Array = []
var _routes: Array = []


func setup(content: ContentDB, app_state: AppState, globe: GlobeView, bar: TimelineBar, hud_root: Control) -> void:
	db = content
	state = app_state
	view = globe
	timeline = bar
	_hud = hud_root
	_build()
	_wire()


func _build() -> void:
	_flat_map = FlatMap.new()
	_flat_map.visible = false
	_hud.add_child(_flat_map)

	var scroll := ScrollContainer.new()
	scroll.anchor_left = 0.0
	scroll.anchor_right = 0.0
	scroll.anchor_top = 0.0
	scroll.anchor_bottom = 1.0
	scroll.offset_left = 20
	scroll.offset_right = 440
	scroll.offset_top = 84
	scroll.offset_bottom = -168
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_hud.add_child(scroll)

	var column := VBoxContainer.new()
	column.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	column.add_theme_constant_override("separation", 10)
	scroll.add_child(column)

	_search_card = PanelContainer.new()
	column.add_child(_search_card)
	var find_column := VBoxContainer.new()
	find_column.add_theme_constant_override("separation", 6)
	_search_card.add_child(find_column)
	find_column.add_child(AppTheme.heading("Where and when", 18))
	find_column.add_child(AppTheme.caption("Search every active pack: places, exhibits, routes. Spaces, poles and the date line are tested."))
	_search = LineEdit.new()
	_search.placeholder_text = "Search: Fiji, Samarkand, Uluburun, Cusco"
	_search.text_changed.connect(_filter_search)
	find_column.add_child(_search)
	_result_list = ItemList.new()
	_result_list.custom_minimum_size = Vector2(0, 170)
	_result_list.focus_mode = Control.FOCUS_ALL
	_result_list.item_activated.connect(_on_result_activated)
	_result_list.item_selected.connect(_on_result_selected)
	find_column.add_child(_result_list)

	var legend_card := PanelContainer.new()
	column.add_child(legend_card)
	var legend_column := VBoxContainer.new()
	legend_column.add_theme_constant_override("separation", 3)
	legend_card.add_child(legend_column)
	legend_column.add_child(AppTheme.heading("Legend", 14))
	_add_legend_row(legend_column, AppTheme.ACCENT, "Documented", "an object or record that exists in a collection")
	_add_legend_row(legend_column, AppTheme.BLUE, "Inferred", "dashed line: a schematic drawn from a source, not a route")
	_add_legend_row(legend_column, AppTheme.VIOLET, "Model output", "a result of a model, shown with its assumptions")
	_add_legend_row(legend_column, AppTheme.GREEN, "Route", "a path stated in the pack; it is a link between places, not a dated voyage")

	_selected_card = PanelContainer.new()
	column.add_child(_selected_card)
	var selected_column := VBoxContainer.new()
	selected_column.add_theme_constant_override("separation", 6)
	_selected_card.add_child(selected_column)
	_selected_label = AppTheme.heading("The atlas", 16)
	_selected_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	selected_column.add_child(_selected_label)
	_selected_body = AppTheme.caption("")
	_selected_body.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	selected_column.add_child(_selected_body)
	var open_row := HBoxContainer.new()
	open_row.add_theme_constant_override("separation", 6)
	var open_gallery := Button.new()
	open_gallery.text = "Gallery"
	open_gallery.pressed.connect(func() -> void: route_requested.emit("museum"))
	open_row.add_child(open_gallery)
	var open_lab := Button.new()
	open_lab.text = "Lab"
	open_lab.pressed.connect(func() -> void: route_requested.emit("lab"))
	open_row.add_child(open_lab)
	_map_button = Button.new()
	_map_button.text = "2D map"
	_map_button.tooltip_text = "Equirectangular map with the same markers, routes and year"
	_map_button.toggle_mode = false
	_map_button.pressed.connect(func() -> void: toggle_map())
	open_row.add_child(_map_button)
	_sim_button = Button.new()
	_sim_button.text = "Sim field"
	_sim_button.toggle_mode = true
	_sim_button.tooltip_text = "Show the water-cost grid that the diffusion model uses"
	_sim_button.toggled.connect(func(enabled: bool) -> void: set_simulation_overlay(enabled))
	open_row.add_child(_sim_button)
	selected_column.add_child(open_row)

	_claims_card = PanelContainer.new()
	_claims_card.anchor_left = 1.0
	_claims_card.anchor_right = 1.0
	_claims_card.anchor_top = 0.0
	_claims_card.anchor_bottom = 1.0
	_claims_card.offset_left = -430
	_claims_card.offset_right = -20
	_claims_card.offset_top = 84
	_claims_card.offset_bottom = 470
	_hud.add_child(_claims_card)
	var claims_column := VBoxContainer.new()
	claims_column.add_theme_constant_override("separation", 6)
	_claims_card.add_child(claims_column)
	claims_column.add_child(AppTheme.heading("Claims and their evidence", 15))
	claims_column.add_child(AppTheme.caption("Colour is the claim type. Confidence is stated, not implied."))
	_claim_list = ItemList.new()
	_claim_list.custom_minimum_size = Vector2(0, 250)
	_claim_list.item_selected.connect(_on_claim_selected)
	claims_column.add_child(_claim_list)
	_claim_detail = RichTextLabel.new()
	_claim_detail.bbcode_enabled = true
	_claim_detail.fit_content = true
	_claim_detail.scroll_active = false
	_claim_detail.custom_minimum_size = Vector2(0, 120)
	claims_column.add_child(_claim_detail)

	_status_label = Label.new()
	_status_label.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_LEFT)
	_status_label.offset_left = 22
	_status_label.offset_top = -172
	_status_label.add_theme_color_override("font_color", AppTheme.ACCENT)
	_status_label.add_theme_font_size_override("font_size", 13)
	_hud.add_child(_status_label)


func _add_legend_row(parent: VBoxContainer, colour: Color, name: String, detail: String) -> void:
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 8)
	var swatch := ColorRect.new()
	swatch.color = colour
	swatch.custom_minimum_size = Vector2(12, 12)
	swatch.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	row.add_child(swatch)
	var label := Label.new()
	label.text = name
	label.add_theme_font_size_override("font_size", 12)
	row.add_child(label)
	var detail_label := Label.new()
	detail_label.text = detail
	detail_label.add_theme_font_size_override("font_size", 11)
	detail_label.add_theme_color_override("font_color", AppTheme.MUTED)
	detail_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	detail_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(detail_label)
	parent.add_child(row)


func _wire() -> void:
	view.marker_activated.connect(_on_marker_activated)
	view.route_activated.connect(show_route)
	_flat_map.place_activated.connect(func(place_id: String) -> void: show_place(place_id))
	_flat_map.exhibit_activated.connect(func(exhibit_id: String) -> void:
		state.select_artifact(exhibit_id, "", "")
		_show_exhibit_card(exhibit_id)
		_fill_claim_list(exhibit_id)
		exhibit_chosen.emit(exhibit_id)
		route_requested.emit("museum"))
	_flat_map.route_activated.connect(show_route)
	view.view_changed.connect(func(view_state: Dictionary) -> void:
		state.set_camera(view_state))
	view.status_changed.connect(_set_status)
	timeline.year_changed.connect(_on_year_changed)
	timeline.filter_changed.connect(_on_filter_changed)


## Rebuilds markers, evidence and bands from the active packs.
func refresh() -> void:
	var points: Array = []
	var exhibit_ids: Array = []
	for exhibit_id in db.exhibit_ids():
		var exhibit := db.get_exhibit(str(exhibit_id))
		var location: Dictionary = exhibit.get("location", {})
		points.append({
			"id": str(exhibit_id),
			"title": str(exhibit.get("title", exhibit_id)),
			"location": {"lat": float(location.get("lat", 0.0)), "lon": float(location.get("lon", 0.0))},
			"precision_km": float(location.get("precision_km", 0.0)),
			"category": "exhibit",
			"theme": str(exhibit.get("theme", "documented_object")),
			"region": str(exhibit.get("region", "")),
			"pack_id": str(exhibit.get("pack_id", "")),
			"date_range": exhibit.get("date_range", {}),
		})
		exhibit_ids.append(str(exhibit_id))
	for place_id in db.place_ids():
		var place := db.get_place(str(place_id))
		points.append({
			"id": str(place_id),
			"title": str(place.get("label", place_id)),
			"location": {"lat": float(place.get("lat", 0.0)), "lon": float(place.get("lon", 0.0))},
			"precision_km": float(place.get("precision_km", 0.0)),
			"category": "place",
			"pack_id": str(place.get("pack_id", "")),
			"region": str(place.get("region", "")),
		})
	_points = points
	view.set_exhibits(_points_for_year())

	var evidence: Array = []
	for exhibit_id in exhibit_ids:
		for item in db.get_exhibit(exhibit_id).get("evidence", []):
			evidence.append(item)
	view.set_evidence(evidence)
	_routes = _route_list()
	view.set_routes(_routes)
	view.set_year(state.year)
	_flat_map.set_data(_points_for_year(), _routes)
	_flat_map.set_year(state.year)
	_update_night_glow()
	_bands = []
	for exhibit_id in exhibit_ids:
		for claim in db.claims_for_exhibit(exhibit_id):
			var range_data: Dictionary = claim.get("date_range", {})
			if not range_data.has("start"):
				continue
			_bands.append({
				"start": int(range_data.get("start", 0)),
				"end": int(range_data.get("end", 0)),
				"color": Color(AppTheme.type_color(str(claim.get("claim_type", ""))), 0.30),
			})
	timeline.set_bands(_bands)
	if timeline.get_parent() != null:
		var region_ids: Array = []
		for region in db.all_regions():
			region_ids.append(str(region.get("id", "")))
		var theme_ids: Array = []
		for theme in db.all_themes():
			theme_ids.append(str(theme.get("id", "")))
		timeline.set_options(region_ids, theme_ids)
	_filter_search(_search.text)


## Shows the flat map and hides the 3D globe, or the other way round. Both read
## the same points, routes, year and selection.
func toggle_map() -> bool:
	_map_mode = not _map_mode
	_flat_map.visible = _map_mode
	view.visible = not _map_mode
	if _map_button != null:
		_map_button.text = "2D globe" if _map_mode else "2D map"
	_set_status("Flat map: same markers, routes and year. Click a place, an exhibit or a route." if _map_mode else "3D globe. Drag to orbit, wheel to zoom.")
	return _map_mode


func map_mode() -> bool:
	return _map_mode


## Turns the water-cost overlay on the globe on or off. The overlay shows the
## same cached grid the diffusion model reads, so the field is not decoration.
func set_simulation_overlay(enabled: bool, remember := true) -> void:
	view.set_overlay_enabled(enabled)
	if _sim_button != null:
		_sim_button.set_pressed_no_signal(enabled)
	if not remember:
		return
	state.set_layout({"sim_overlay": enabled})
	if enabled:
		var size := view.overlay_grid_size()
		_sim_button.tooltip_text = "Water costs %d times land in the diffusion model. Grid: %d by %d cells." % [
			int(round(OceanCostGrid.WATER_COST)), size.x, size.y]
		_set_status("Simulation overlay: open water costs %d times land. A model field, not a route." % int(round(OceanCostGrid.WATER_COST)))
	else:
		_set_status("Simulation overlay off.")


func toggle_simulation_overlay() -> bool:
	set_simulation_overlay(not view.overlay_enabled())
	return view.overlay_enabled()


func simulation_overlay_enabled() -> bool:
	return view.overlay_enabled()


func _route_list() -> Array:
	var list: Array = []
	for route_id in db.route_ids():
		var route := db.get_route(str(route_id))
		var points: Array = []
		for point in route.get("points", []):
			if point is Array and (point as Array).size() == 2:
				points.append([float((point as Array)[0]), float((point as Array)[1])])
		list.append({
			"id": str(route_id),
			"label": str(route.get("label", route_id)),
			"kind": str(route.get("kind", "overland")),
			"points": points,
			"date_range": route.get("date_range", {}),
			"summary": str(route.get("summary", "")),
			"pack_id": str(route.get("pack_id", "")),
		})
	return list


func set_exhibit(exhibit_id: String) -> void:
	var exhibit := db.get_exhibit(exhibit_id)
	if exhibit.is_empty():
		return
	state.select_artifact(exhibit_id, state.media_id, "")
	_show_exhibit_card(exhibit_id)
	_fill_claim_list(exhibit_id)
	if not state.claim_id.is_empty():
		_select_claim(state.claim_id, true)


func _show_exhibit_card(exhibit_id: String) -> void:
	var exhibit := db.get_exhibit(exhibit_id)
	if exhibit.is_empty():
		return
	var range_data: Dictionary = exhibit.get("date_range", {})
	var location: Dictionary = exhibit.get("location", {})
	_selected_label.text = str(exhibit.get("title", exhibit_id))
	_selected_body.text = "%s\nLocation: %s, precision about %d km (%s)\nRegion: %s · Theme: %s · Pack: %s" % [
		AtlasMath.format_range(int(range_data.get("start", 0)), int(range_data.get("end", 0))),
		str(location.get("status", "")).replace(":", " -"),
		int(location.get("precision_km", 0)),
		str(exhibit.get("region", "")).replace("_", " "),
		str(exhibit.get("region", "")).replace("_", " "),
		str(exhibit.get("theme", "")).replace("_", " "),
		str(exhibit.get("pack_id", "")),
	]
	_timeline_year_sync()


func _fill_claim_list(exhibit_id: String) -> void:
	_claim_list.clear()
	for claim in db.claims_for_exhibit(exhibit_id):
		var index := _claim_list.add_item("%s · %s (%s)" % [
			AppTheme.type_label(str(claim.get("claim_type", ""))),
			str(claim.get("short_label", claim.get("id", ""))),
			str(claim.get("confidence", "")),
		])
		_claim_list.set_item_metadata(index, str(claim.get("id", "")))
		_claim_list.set_item_custom_fg_color(index, AppTheme.type_color(str(claim.get("claim_type", ""))))


func select_claim(claim_id: String, silent := false) -> void:
	_select_claim(claim_id, silent)


func show_place(place_id: String) -> void:
	var place := db.get_place(place_id)
	if place.is_empty():
		return
	state.select_place(place_id)
	view.fly_to(float(place.get("lat", 0.0)), float(place.get("lon", 0.0)), 21.0, 1.2)
	_selected_label.text = str(place.get("label", place_id))
	_selected_body.text = "%s · %s\nPrecision: about %d km. %s\nRecorded as a place, not as a dated event. Pack: %s" % [
		str(place.get("region", "")).replace("_", " ").capitalize(),
		_latlon(float(place.get("lat", 0.0)), float(place.get("lon", 0.0))),
		int(place.get("precision_km", 0)),
		str(place.get("note", "")),
		str(place.get("pack_id", "")),
	]
	_set_status("Place: %s. Not a claim and not a date." % str(place.get("label", "")))
	place_chosen.emit(place_id)


func show_route(route_id: String) -> void:
	var route := db.get_route(route_id)
	if route.is_empty():
		return
	state.select_route(route_id)
	var points: Array = route.get("points", [])
	if not points.is_empty():
		var first: Array = points[0]
		view.fly_to(float(first[0]), float(first[1]), 30.0, 1.2)
	_selected_label.text = str(route.get("label", route_id))
	var range_data: Dictionary = route.get("date_range", {})
	_selected_body.text = "%s · %s\n%s\nDate window: %s (%s). Pack: %s" % [
		str(route.get("kind", "")).capitalize(),
		"%d point(s)" % points.size(),
		str(route.get("summary", "")),
		AtlasMath.format_range(int(range_data.get("start", 0)), int(range_data.get("end", 0))),
		str(range_data.get("basis", "")),
		str(route.get("pack_id", "")),
	]
	_flat_map.select_route(route_id)
	_set_status("Route: %s. A stated link between places, not a dated voyage." % str(route.get("label", "")))


## Pack text is user-supplied after an import, so a bracket must never become
## markup in the claim card.
static func escape_bbcode(text: String) -> String:
	return text.replace("[", "[lb]")


func _latlon(lat: float, lon: float) -> String:
	return "%.1f%s %.1f%s" % [absf(lat), "N" if lat >= 0.0 else "S", absf(lon), "E" if lon >= 0.0 else "W"]


func _select_claim(claim_id: String, silent := false) -> void:
	if claim_id.is_empty():
		return
	var exhibit_id := state.exhibit_id
	if exhibit_id.is_empty():
		exhibit_id = db.exhibit_ids()[0] if not db.exhibit_ids().is_empty() else ""
	var claim := db.get_claim(exhibit_id, claim_id)
	if claim.is_empty():
		# The claim may belong to another active pack.
		for candidate in db.exhibit_ids():
			claim = db.get_claim(str(candidate), claim_id)
			if not claim.is_empty():
				exhibit_id = str(candidate)
				break
	if claim.is_empty():
		return
	state.select_claim(claim_id)
	var detail := PackedStringArray()
	detail.append("[b]%s[/b] (%s, confidence %s)" % [
		AppTheme.type_label(str(claim.get("claim_type", ""))), str(claim.get("id", "")), str(claim.get("confidence", ""))])
	detail.append(escape_bbcode(str(claim.get("text", ""))))
	detail.append("[color=#9cb0c6]Locator: %s[/color]" % escape_bbcode(str(claim.get("locator", "none"))))
	for source in db.sources_for_claim(claim):
		detail.append("[color=#73b8fa]Source:[/color] %s (%s) — %s" % [
			escape_bbcode(str(source.get("title", ""))), str(source.get("year", "")), escape_bbcode(str(source.get("url", "")))])
	for other in claim.get("competing", []):
		detail.append("[color=#f9c759]Competing view:[/color] " + escape_bbcode(str(other)))
	var range_data: Dictionary = claim.get("date_range", {})
	if range_data.has("start"):
		detail.append("[color=#9cb0c6]Date window: %s (%s)[/color]" % [
			AtlasMath.format_range(int(range_data.get("start", 0)), int(range_data.get("end", 0))),
			escape_bbcode(str(range_data.get("basis", "")))])
	_claim_detail.text = "\n".join(detail)
	if not silent:
		for index in _claim_list.item_count:
			if str(_claim_list.get_item_metadata(index)) == claim_id:
				_claim_list.select(index)
				break
	claim_chosen.emit(claim_id)


func _on_claim_selected(index: int) -> void:
	_select_claim(str(_claim_list.get_item_metadata(index)), true)


func _on_marker_activated(point_id: String) -> void:
	if db.places.has(point_id):
		show_place(point_id)
		return
	state.select_artifact(point_id, "", "")
	_show_exhibit_card(point_id)
	_fill_claim_list(point_id)
	exhibit_chosen.emit(point_id)
	route_requested.emit("museum")


## Markers follow the timeline: an exhibit whose date window is outside the
## selected year is hidden, while a place (which has no date) stays.
func _points_for_year() -> Array:
	var result: Array = []
	for point in _points:
		if not matches_filter(point, state.filter_region, state.filter_topic):
			continue
		if str(point.get("category", "place")) != "exhibit":
			result.append(point)
			continue
		var range_data: Dictionary = point.get("date_range", {})
		if range_data.is_empty() or not range_data.has("start"):
			result.append(point)
			continue
		if state.year >= int(range_data.get("start", 0)) - 60 and state.year <= int(range_data.get("end", 0)) + 60:
			result.append(point)
	return result


func _update_night_glow() -> void:
	var total := 0
	var visible := 0
	for point in _points:
		if str(point.get("category", "place")) != "exhibit":
			continue
		total += 1
		var range_data: Dictionary = point.get("date_range", {})
		if range_data.is_empty() or state.year >= int(range_data.get("start", 0)) - 60 and state.year <= int(range_data.get("end", 0)) + 60:
			visible += 1
	view.set_night_glow(0.15 + 0.65 * (float(visible) / float(maxi(1, total))))


func _on_year_changed(year: int) -> void:
	state.set_year(year)
	var exhibit := db.get_exhibit(state.exhibit_id)
	var visible := 0
	for claim in exhibit.get("claims", []):
		var range_data: Dictionary = claim.get("date_range", {})
		if not range_data.has("start"):
			continue
		if int(range_data.get("start", 0)) <= year + 60 and int(range_data.get("end", 0)) >= year - 60:
			visible += 1
	_set_status("%s · %d claim(s) in this window" % [AtlasMath.format_year(year), visible])
	view.set_year(year)
	view.set_exhibits(_points_for_year())
	_flat_map.set_year(year)
	_flat_map.set_data(_points_for_year(), _routes)
	_update_night_glow()


func _on_filter_changed(region: String, topic: String) -> void:
	state.set_filters(region, topic)
	state.set_layout({"filter_region": region, "filter_topic": topic})
	var points := _points_for_year()
	view.set_exhibits(points)
	_flat_map.set_data(points, _routes)
	_filter_search(_search.text)
	if not state.exhibit_id.is_empty():
		_fill_claim_list(state.exhibit_id)
	_set_status("Filter: %s / %s · %d marker(s)" % [region, topic, points.size()])


## A point passes when it is in the chosen region and, for an exhibit, in the
## chosen topic. Places have no topic, so a topic filter keeps them.
static func matches_filter(point: Dictionary, region: String, topic: String) -> bool:
	if region != "all" and str(point.get("region", "")) != region:
		return false
	if topic != "all" and str(point.get("category", "")) == "exhibit" and str(point.get("theme", "")) != topic:
		return false
	return true


func _entry_matches(entry: Dictionary) -> bool:
	if state.filter_region == "all" and state.filter_topic == "all":
		return true
	var kind := str(entry.get("kind", ""))
	var id := str(entry.get("id", ""))
	if kind == "exhibit":
		var exhibit := db.get_exhibit(id)
		return matches_filter({"category": "exhibit", "region": str(exhibit.get("region", "")),
			"theme": str(exhibit.get("theme", ""))}, state.filter_region, state.filter_topic)
	if kind == "place":
		var place := db.get_place(id)
		return matches_filter({"category": "place", "region": str(place.get("region", ""))},
			state.filter_region, state.filter_topic)
	# Routes and presets carry no region or topic, so a filter leaves them.
	return true


func _filter_search(text: String) -> void:
	if _result_list == null:
		return
	_result_list.clear()
	_results.clear()
	var needle := text.strip_edges().to_lower()
	for entry in db.search_entries():
		if not (needle.is_empty() or str(entry.get("label", "")).to_lower().contains(needle)):
			continue
		if str(entry.get("kind", "")) == "tour":
			continue
		if not _entry_matches(entry):
			continue
		var line := "%s · %s" % [str(entry.get("kind", "")).capitalize(), str(entry.get("label", ""))]
		var index := _result_list.add_item(line)
		_result_list.set_item_metadata(index, entry)
		match str(entry.get("kind", "")):
			"exhibit":
				_result_list.set_item_custom_fg_color(index, AppTheme.ACCENT)
			"route":
				_result_list.set_item_custom_fg_color(index, AppTheme.GREEN)
			"preset":
				_result_list.set_item_custom_fg_color(index, AppTheme.VIOLET)
		_results.append(entry)


func _on_result_selected(index: int) -> void:
	var entry: Dictionary = _result_list.get_item_metadata(index)
	match str(entry.get("kind", "")):
		"place":
			show_place(str(entry.get("id", "")))
		"route":
			show_route(str(entry.get("id", "")))
		"exhibit":
			_show_exhibit_card(str(entry.get("id", "")))
			_fill_claim_list(str(entry.get("id", "")))


func _on_result_activated(index: int) -> void:
	var entry: Dictionary = _result_list.get_item_metadata(index)
	match str(entry.get("kind", "")):
		"place":
			show_place(str(entry.get("id", "")))
			route_requested.emit("globe")
		"route":
			show_route(str(entry.get("id", "")))
			route_requested.emit("globe")
		"exhibit":
			state.select_artifact(str(entry.get("id", "")), "", "")
			_show_exhibit_card(str(entry.get("id", "")))
			_fill_claim_list(str(entry.get("id", "")))
			route_requested.emit("museum")
		"preset":
			route_requested.emit("lab")


func _timeline_year_sync() -> void:
	if timeline != null:
		timeline.set_year(state.year, true)


func _set_status(text: String) -> void:
	_status_label.text = text
	status_changed.emit(text)


func set_claims_visible(visible: bool) -> void:
	if _claims_card != null:
		_claims_card.visible = visible


func set_hud_visible(visible: bool) -> void:
	if _hud != null:
		_hud.visible = visible


func status_text() -> String:
	return _status_label.text if _status_label != null else ""


func search_text() -> String:
	return _search.text if _search != null else ""
