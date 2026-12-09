class_name FlatMap
extends Control

## The equirectangular companion to the globe.
##
## Same markers, same routes, same timeline window, same clicks. A flat map is
## the right shape for comparing a whole ocean at once; it is not a different
## data set, and it draws no borders.

signal place_activated(place_id: String)
signal exhibit_activated(exhibit_id: String)
signal route_activated(route_id: String)

var points: Array = []
var routes: Array = []
var year := 1200
var selected_route := ""
var _texture: Texture2D
var _hover := {}
var _toast := ""


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_STOP
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_texture = load("res://assets/earth_albedo.jpg")
	_ensure_hint()


func _ensure_hint() -> void:
	if get_child_count() > 0:
		return
	var hint := Label.new()
	hint.name = "Hint"
	hint.text = "Flat map (equirectangular). Click a place, an exhibit or a route. Same data and same year as the globe."
	hint.set_anchors_and_offsets_preset(Control.PRESET_TOP_LEFT)
	hint.offset_left = 452
	hint.offset_right = 1000
	hint.offset_top = 86
	hint.add_theme_font_size_override("font_size", 12)
	hint.add_theme_color_override("font_color", Color(0.72, 0.78, 0.86))
	hint.horizontal_alignment = HORIZONTAL_ALIGNMENT_LEFT
	hint.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	hint.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(hint)


func set_data(new_points: Array, new_routes: Array) -> void:
	points = new_points
	routes = new_routes
	queue_redraw()


func set_year(new_year: int) -> void:
	year = new_year
	queue_redraw()


func select_route(route_id: String) -> void:
	selected_route = route_id
	queue_redraw()


func _map_rect() -> Rect2:
	var margin := 28.0
	var top := 84.0
	var bottom := 150.0
	return Rect2(Vector2(margin, top), Vector2(maxf(10.0, size.x - margin * 2.0), maxf(10.0, size.y - top - bottom)))


## Equirectangular projection, half-pixel inset so a pole is not clipped.
func project(lat: float, lon: float) -> Vector2:
	var rect := _map_rect()
	var u := (AtlasMath.wrap_lon(lon) + 180.0) / 360.0
	var v := (90.0 - AtlasMath.clamp_lat(lat)) / 180.0
	return rect.position + Vector2(u * rect.size.x, v * rect.size.y)


func unproject(position: Vector2) -> Vector2:
	var rect := _map_rect()
	var u := clampf((position.x - rect.position.x) / maxf(1.0, rect.size.x), 0.0, 1.0)
	var v := clampf((position.y - rect.position.y) / maxf(1.0, rect.size.y), 0.0, 1.0)
	return Vector2(90.0 - v * 180.0, AtlasMath.wrap_lon(u * 360.0 - 180.0))


func is_route_active(route: Dictionary) -> bool:
	var range_data: Dictionary = route.get("date_range", {})
	if range_data.is_empty() or not range_data.has("start"):
		return true
	return year >= int(range_data.get("start", 0)) - 60 and year <= int(range_data.get("end", 0)) + 60


func _draw() -> void:
	var rect := _map_rect()
	draw_rect(rect, Color(0.03, 0.05, 0.08, 1.0), true)
	if _texture != null:
		draw_texture_rect(_texture, rect, false, Color(0.82, 0.87, 0.95, 0.92))
	draw_rect(rect, Color(0.25, 0.32, 0.42, 0.9), false, 1.0)

	# Graticule every 30 degrees. No borders, no coastlines drawn as history.
	for lon in range(-180, 181, 30):
		var a := project(-85.0, float(lon))
		var b := project(85.0, float(lon))
		draw_line(a, b, Color(1.0, 1.0, 1.0, 0.08), 1.0)
	for lat in range(-60, 61, 30):
		var a := project(float(lat), -180.0)
		var b := project(float(lat), 180.0)
		draw_line(a, b, Color(1.0, 1.0, 1.0, 0.08), 1.0)
	var equator_a := project(0.0, -180.0)
	var equator_b := project(0.0, 180.0)
	draw_line(equator_a, equator_b, Color(1.0, 0.86, 0.5, 0.22), 1.0)

	for route in routes:
		if not is_route_active(route):
			continue
		var route_id := str(route.get("id", ""))
		var colour := Color(0.42, 0.88, 0.62) if str(route.get("kind", "")) == "overland" else Color(0.36, 0.72, 1.0)
		var alpha := 0.95 if route_id == selected_route else 0.55
		var previous := Vector2.ZERO
		var has_previous := false
		for point in route.get("points", []):
			if not (point is Array) or (point as Array).size() != 2:
				continue
			var current := project(float((point as Array)[0]), float((point as Array)[1]))
			if has_previous:
				draw_line(previous, current, Color(colour.r, colour.g, colour.b, alpha), 2.0 if route_id == selected_route else 1.4)
			previous = current
			has_previous = true

	for point in points:
		var category := str(point.get("category", "place"))
		var colour := AppTheme.ACCENT if category == "exhibit" else Color(0.88, 0.93, 1.0)
		if category == "exhibit":
			colour = AppTheme.type_color(str(point.get("theme", "documented_object")))
		var pos := project(float((point.get("location", {}) as Dictionary).get("lat", 0.0)),
			float((point.get("location", {}) as Dictionary).get("lon", 0.0)))
		var radius := 4.0 if category == "exhibit" else 3.0
		draw_circle(pos, radius + 2.0, Color(0.0, 0.0, 0.0, 0.45))
		draw_circle(pos, radius, colour)
		if category == "exhibit":
			draw_arc(pos, radius + 4.0, 0.0, TAU, 20, Color(colour.r, colour.g, colour.b, 0.65), 1.0)
		if not _hover.is_empty() and str(_hover.get("id", "")) == str(point.get("id", "")):
			draw_arc(pos, radius + 7.0, 0.0, TAU, 24, Color(1.0, 1.0, 1.0, 0.85), 1.4)

	if not _hover.is_empty():
		var text := str(_hover.get("title", ""))
		var anchor := project(float((_hover.get("location", {}) as Dictionary).get("lat", 0.0)),
			float((_hover.get("location", {}) as Dictionary).get("lon", 0.0)))
		var font := ThemeDB.fallback_font
		var width := font.get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, 13).x + 14.0
		var origin := Vector2(clampf(anchor.x + 10.0, rect.position.x, rect.end.x - width), anchor.y - 26.0)
		draw_rect(Rect2(origin, Vector2(width, 20.0)), Color(0.02, 0.03, 0.05, 0.9), true)
		draw_string(font, origin + Vector2(7.0, 15.0), text, HORIZONTAL_ALIGNMENT_LEFT, -1, 13, Color(0.95, 0.97, 1.0))

	if not _toast.is_empty():
		draw_string(ThemeDB.fallback_font, Vector2(rect.position.x + 8.0, rect.end.y - 10.0), _toast,
			HORIZONTAL_ALIGNMENT_LEFT, -1, 12, Color(0.75, 0.82, 0.9))


func _nearest_point(local: Vector2) -> Dictionary:
	var best: Dictionary = {}
	var best_distance := 9.0
	for point in points:
		var location: Dictionary = point.get("location", {})
		var pos := project(float(location.get("lat", 0.0)), float(location.get("lon", 0.0)))
		var distance := pos.distance_to(local)
		if distance < best_distance:
			best_distance = distance
			best = point
	return best


func _route_at(local: Vector2) -> String:
	for route in routes:
		if not is_route_active(route):
			continue
		var points_list: Array = route.get("points", [])
		for index in points_list.size() - 1:
			var a: Array = points_list[index]
			var b: Array = points_list[index + 1]
			var pa := project(float(a[0]), float(a[1]))
			var pb := project(float(b[0]), float(b[1]))
			if Geometry2D.get_closest_point_to_segment(local, pa, pb).distance_to(local) <= 5.0:
				return str(route.get("id", ""))
	return ""


func _gui_input(event: InputEvent) -> void:
	if event is InputEventMouseMotion:
		var motion := event as InputEventMouseMotion
		var nearest := _nearest_point(motion.position)
		if str(nearest.get("id", "")) != str(_hover.get("id", "")):
			_hover = nearest
			queue_redraw()
		return
	if event is InputEventMouseButton:
		var click := event as InputEventMouseButton
		if click.button_index != MOUSE_BUTTON_LEFT or not click.pressed:
			return
		var nearest := _nearest_point(click.position)
		if not nearest.is_empty():
			if str(nearest.get("category", "")) == "exhibit":
				exhibit_activated.emit(str(nearest.get("id", "")))
			else:
				place_activated.emit(str(nearest.get("id", "")))
			accept_event()
			return
		var route_id := _route_at(click.position)
		if not route_id.is_empty():
			select_route(route_id)
			route_activated.emit(route_id)
			accept_event()
			return
		var latlon := unproject(click.position)
		_toast = "%.1f%s %.1f%s" % [absf(latlon.x), "N" if latlon.x >= 0.0 else "S",
			absf(latlon.y), "E" if latlon.y >= 0.0 else "W"]
		queue_redraw()
