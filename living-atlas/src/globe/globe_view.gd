class_name GlobeView
extends Node3D

## The globe: a textured sphere, an orbit camera, clustered markers, evidence
## overlays and a fly-to move.
##
## Coordinates: the mesh and the markers use the same formula (see GlobeMesh),
## so a marker at 178 E really sits over 178 E.

signal marker_activated(exhibit_id: String)
signal route_activated(route_id: String)
signal view_changed(view: Dictionary)
signal status_changed(text: String)

const GLOBE_RADIUS := 10.0
const OVERLAY_SCALE := 1.004
const SUN_DIR := Vector3(0.28, 0.34, -0.90)
const LAYER_GLOBE := 1
const MIN_DISTANCE := 13.5
const MAX_DISTANCE := 58.0
const START_LAT := 10.0
const START_LON := 152.0

var camera: Camera3D
var _earth: MeshInstance3D
var _atmosphere: MeshInstance3D
var _stars: MultiMeshInstance3D
var _marker_root: Node3D
var _arc_root: Node3D
var _sun: DirectionalLight3D
var _marker_screen: Array = []
var _cluster_rule := 14.0

var lat := START_LAT
var lon := START_LON
var distance := 34.0

var _dragging := false
var _drag_distance := 0.0
var _tween: Tween
var _rings := 192
var _segments := 96
var _detail_built := Vector2i(0, 0)
var _markers: Array = []
var _atmosphere_enabled := true
var _star_count := 900
var _exhibits: Array = []
var _routes: RouteArcs
var _night_glow := 0.0
var _clouds := true
var _drag_velocity := Vector2.ZERO
var _last_click_ms := 0
var _last_click_pos := Vector2.ZERO
var _drag_moved := false
var _gamepad_look := Vector2(0.0, 0.0)
var _marker_dirty := false
var _marker_age := 0.0
var _overlay: MeshInstance3D
var _overlay_enabled := false
var _overlay_grid: OceanCostGrid


func _ready() -> void:
	_build_camera()
	_build_starfield()
	_build_earth()
	_build_overlay()
	_build_sun()
	_marker_root = Node3D.new()
	_marker_root.name = "Markers"
	add_child(_marker_root)
	_arc_root = Node3D.new()
	_arc_root.name = "Evidence"
	add_child(_arc_root)
	_routes = RouteArcs.new()
	_routes.name = "RouteArcs"
	add_child(_routes)
	_routes.setup(camera)
	_routes.route_activated.connect(func(route_id: String) -> void: route_activated.emit(route_id))
	_apply_view()


func configure_detail(rings: int, segments: int) -> void:
	_rings = maxi(48, rings)
	_segments = maxi(32, segments)
	if is_inside_tree() and _earth != null:
		_rebuild_earth_mesh()


func set_atmosphere_enabled(enabled: bool) -> void:
	_atmosphere_enabled = enabled
	if _atmosphere != null:
		_atmosphere.visible = enabled


func set_star_count(count: int) -> void:
	_star_count = maxi(0, count)
	if is_inside_tree():
		_build_starfield()


func _build_camera() -> void:
	camera = Camera3D.new()
	camera.name = "GlobeCamera"
	camera.fov = 44.0
	camera.near = 0.08
	camera.far = 4000.0
	camera.cull_mask = LAYER_GLOBE
	camera.current = true
	add_child(camera)


func _build_sun() -> void:
	_sun = DirectionalLight3D.new()
	_sun.name = "Sun"
	_sun.light_energy = 0.0  # the shader does the lighting; the light is for the museum layer only
	_sun.light_cull_mask = LAYER_GLOBE
	_sun.shadow_enabled = false
	add_child(_sun)


func _build_earth() -> void:
	_earth = MeshInstance3D.new()
	_earth.name = "Earth"
	_earth.layers = LAYER_GLOBE
	var material := ShaderMaterial.new()
	var shader := load("res://src/globe/shaders/earth.gdshader")
	if shader != null:
		material.shader = shader
		var albedo := load("res://assets/earth_albedo.jpg")
		if albedo is Texture2D:
			material.set_shader_parameter("albedo_tex", albedo)
		var ocean := load("res://assets/earth_ocean_mask.png")
		if ocean is Texture2D:
			material.set_shader_parameter("ocean_mask", ocean)
		material.set_shader_parameter("sun_dir", SUN_DIR.normalized())
	_earth.material_override = material
	_earth.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(_earth)

	_atmosphere = MeshInstance3D.new()
	_atmosphere.name = "Atmosphere"
	_atmosphere.layers = LAYER_GLOBE
	var shell := SphereMesh.new()
	shell.radius = GLOBE_RADIUS * 1.035
	shell.height = GLOBE_RADIUS * 2.07
	shell.radial_segments = 96
	shell.rings = 48
	_atmosphere.mesh = shell
	var atmo_material := ShaderMaterial.new()
	var atmo_shader := load("res://src/globe/shaders/atmosphere.gdshader")
	if atmo_shader != null:
		atmo_material.shader = atmo_shader
		atmo_material.set_shader_parameter("sun_dir", SUN_DIR.normalized())
	_atmosphere.material_override = atmo_material
	_atmosphere.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(_atmosphere)

	_rebuild_earth_mesh()


func _rebuild_earth_mesh() -> void:
	if _earth == null:
		return
	_earth.mesh = GlobeMesh.build(GLOBE_RADIUS, _rings, _segments)
	_detail_built = Vector2i(_rings, _segments)


## The simulation overlay is a transparent shell just above the surface. It
## draws the cached water-cost grid the diffusion model uses, so the field on
## the globe is the same field in the model.
func _build_overlay() -> void:
	if _overlay != null:
		return
	_overlay = MeshInstance3D.new()
	_overlay.name = "SimulationOverlay"
	_overlay.layers = LAYER_GLOBE
	_overlay.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	var shell := SphereMesh.new()
	shell.radius = GLOBE_RADIUS * OVERLAY_SCALE
	shell.height = GLOBE_RADIUS * OVERLAY_SCALE * 2.0
	shell.radial_segments = 128
	shell.rings = 64
	_overlay.mesh = shell
	var material := ShaderMaterial.new()
	var shader := load("res://src/globe/shaders/simulation_overlay.gdshader")
	if shader != null:
		material.shader = shader
	_overlay.material_override = material
	_overlay.visible = _overlay_enabled
	add_child(_overlay)
	_apply_overlay_grid()


func _active_grid() -> OceanCostGrid:
	return _overlay_grid if _overlay_grid != null else OceanCostGrid.shared()


func _apply_overlay_grid() -> void:
	if _overlay == null:
		return
	var material := _overlay.material_override as ShaderMaterial
	var grid := _active_grid()
	if material == null or grid == null:
		return
	var texture := grid.texture()
	if texture != null:
		material.set_shader_parameter("cost_tex", texture)


func set_overlay_grid(grid: OceanCostGrid) -> void:
	_overlay_grid = grid
	_apply_overlay_grid()


func set_overlay_enabled(enabled: bool) -> void:
	_overlay_enabled = enabled
	if _overlay != null:
		_overlay.visible = enabled
	if enabled:
		_apply_overlay_grid()


func overlay_enabled() -> bool:
	return _overlay_enabled


## The size of the sampled grid that the overlay and the models share.
func overlay_grid_size() -> Vector2i:
	var grid := _active_grid()
	if grid == null or not grid.is_ready():
		return Vector2i.ZERO
	return Vector2i(grid.cols, grid.rows)


func _build_starfield() -> void:
	if _stars != null and is_instance_valid(_stars):
		_stars.queue_free()
		_stars = null
	if _star_count <= 0:
		return
	_stars = MultiMeshInstance3D.new()
	_stars.name = "Stars"
	_stars.layers = LAYER_GLOBE
	_stars.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	var quad := QuadMesh.new()
	quad.size = Vector2.ONE
	var material := ShaderMaterial.new()
	var shader := load("res://src/globe/shaders/stars.gdshader")
	if shader != null:
		material.shader = shader
	quad.material = material
	var multi := MultiMesh.new()
	multi.transform_format = MultiMesh.TRANSFORM_3D
	multi.use_colors = true
	multi.mesh = quad
	multi.instance_count = _star_count
	var rng := RandomNumberGenerator.new()
	rng.seed = 20260101
	for i in _star_count:
		var dir := _random_unit(rng)
		var size := rng.randf_range(1.1, 3.4)
		var basis := Basis.IDENTITY.scaled(Vector3(size, size, size))
		multi.set_instance_transform(i, Transform3D(basis, dir * 900.0))
		var warmth := rng.randf()
		multi.set_instance_color(i, Color(0.75 + warmth * 0.25, 0.8 + warmth * 0.15, 1.0, rng.randf_range(0.25, 0.85)))
	_stars.multimesh = multi
	add_child(_stars)


func _random_unit(rng: RandomNumberGenerator) -> Vector3:
	var z := rng.randf_range(-1.0, 1.0)
	var theta := rng.randf_range(0.0, TAU)
	var r := sqrt(maxf(0.0, 1.0 - z * z))
	return Vector3(r * cos(theta), z, r * sin(theta))


# --- camera -----------------------------------------------------------------

func _apply_view() -> void:
	if camera == null:
		return
	lat = AtlasMath.clamp_lat(lat)
	lon = AtlasMath.wrap_lon(lon)
	distance = clampf(distance, MIN_DISTANCE, MAX_DISTANCE)
	camera.position = AtlasMath.lonlat_to_unit(lat, lon) * distance
	camera.look_at(Vector3.ZERO, Vector3.UP)
	_update_cluster_rule()
	view_changed.emit(view_state())


func _update_cluster_rule() -> void:
	if distance > 44.0:
		_cluster_rule = 16.0
	elif distance > 30.0:
		_cluster_rule = 9.0
	elif distance > 19.0:
		_cluster_rule = 4.0
	else:
		_cluster_rule = 0.0


func view_state() -> Dictionary:
	return {"lat": lat, "lon": lon, "distance": distance}


func restore_view(view: Dictionary) -> void:
	if view.is_empty():
		return
	fly_to(float(view.get("lat", lat)), float(view.get("lon", lon)), float(view.get("distance", distance)), 0.0)


func reset_view() -> void:
	fly_to(START_LAT, START_LON, 34.0, 0.9)


## Moves the camera along the shortest longitude path, so a jump across the
## antimeridian does not swing the long way round the planet.
func fly_to(target_lat: float, target_lon: float, target_distance := -1.0, duration := 1.1) -> void:
	target_lat = AtlasMath.clamp_lat(target_lat)
	var delta_lon := AtlasMath.shortest_lon_delta(lon, target_lon)
	var end_lon := lon + delta_lon
	var end_distance := target_distance if target_distance > 0.0 else distance
	end_distance = clampf(end_distance, MIN_DISTANCE, MAX_DISTANCE)
	if _tween != null and _tween.is_valid():
		_tween.kill()
	if duration <= 0.0:
		lat = target_lat
		lon = AtlasMath.wrap_lon(end_lon)
		distance = end_distance
		_apply_view()
		return
	_dragging = false
	_tween = create_tween()
	_tween.set_trans(Tween.TRANS_CUBIC)
	_tween.set_ease(Tween.EASE_IN_OUT)
	_tween.tween_method(func(t: float) -> void:
		lat = lerpf(lat, target_lat, t)
		lon = lerpf(lon, end_lon, t)
		distance = lerpf(distance, end_distance, t)
		_apply_view(), 0.0, 1.0, duration)
	status_changed.emit("Flying to %s, %s" % [AtlasMath.format_year(0), _format_latlon(target_lat, target_lon)])


func _format_latlon(target_lat: float, target_lon: float) -> String:
	var ns := "N" if target_lat >= 0.0 else "S"
	var ew := "E" if target_lon >= 0.0 else "W"
	return "%.1f%s %.1f%s" % [absf(target_lat), ns, absf(target_lon), ew]


# --- markers ----------------------------------------------------------------

func set_exhibits(exhibits: Array) -> void:
	_exhibits = exhibits
	_rebuild_markers()


func set_evidence(evidence: Array) -> void:
	for child in _arc_root.get_children():
		child.queue_free()
	# Inferred connections are drawn as dashes, model output as a translucent
	# band, so the three kinds of evidence never look the same.
	var dashes := _make_instanced_dashes()
	for item in evidence:
		var kind := str(item.get("kind", "observed"))
		var route: Variant = item.get("route", [])
		if not (route is Array) or route.size() < 2:
			continue
		var colour := _kind_color(kind)
		for i in route.size() - 1:
			var a: Array = route[i]
			var b: Array = route[i + 1]
			var points := MarkerCluster.arc_points(float(a[0]), float(a[1]), float(b[0]), float(b[1]), 26)
			_add_dashes(dashes, points, colour, 1.0 if kind == "inferred" else 0.6)
	_arc_root.add_child(dashes)


func _make_instanced_dashes() -> MultiMeshInstance3D:
	var node := MultiMeshInstance3D.new()
	node.layers = LAYER_GLOBE
	node.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	var quad := QuadMesh.new()
	quad.size = Vector2(0.20, 0.055)
	var material := StandardMaterial3D.new()
	material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	material.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	material.vertex_color_use_as_albedo = true
	material.cull_mode = BaseMaterial3D.CULL_DISABLED
	quad.material = material
	var multi := MultiMesh.new()
	multi.transform_format = MultiMesh.TRANSFORM_3D
	multi.use_colors = true
	multi.mesh = quad
	multi.instance_count = 0
	node.multimesh = multi
	return node


func _add_dashes(node: MultiMeshInstance3D, points: Array, colour: Color, alpha: float) -> void:
	var multi := node.multimesh
	var start := multi.visible_instance_count if multi.visible_instance_count > 0 else multi.instance_count
	multi.instance_count = start + points.size()
	for i in points.size():
		var dir: Vector3 = points[i]
		var next: Vector3 = points[mini(i + 1, points.size() - 1)]
		var tangent := (next - dir).normalized()
		if tangent.length() < 0.001:
			tangent = Vector3.UP.cross(dir).normalized()
		var normal := dir
		var side := tangent.cross(normal).normalized()
		var basis := Basis(tangent, normal, side)
		multi.set_instance_transform(start + i, Transform3D(basis, dir * (GLOBE_RADIUS * 1.006)))
		var visible_dash := (i % 3) != 2
		multi.set_instance_color(start + i, Color(colour.r, colour.g, colour.b, 0.0 if not visible_dash else 0.85 * alpha))
	multi.visible_instance_count = multi.instance_count


func _kind_color(kind: String) -> Color:
	match kind:
		"observed", "documented":
			return Color(0.95, 0.86, 0.55)
		"inferred":
			return Color(0.45, 0.78, 0.95)
		"model":
			return Color(0.78, 0.55, 0.95)
	return Color(0.9, 0.9, 0.9)


## Routes come from the active packs; the controller refreshes them whenever a
## pack is toggled or a route is selected.
func set_routes(list: Array) -> void:
	if _routes == null:
		return
	_routes.set_routes(list)


func set_year(year: int) -> void:
	if _routes != null:
		_routes.set_year(year)


## Strength of the night-side warm glow, scaled by the number of sites in the
## current window. It is decoration on the basemap, not a measure of population.
func set_night_glow(strength: float) -> void:
	_night_glow = clampf(strength, 0.0, 1.0)
	if _earth != null and _earth.material_override is ShaderMaterial:
		(_earth.material_override as ShaderMaterial).set_shader_parameter("night_glow", _night_glow)


func set_clouds_enabled(enabled: bool) -> void:
	_clouds = enabled
	if _earth != null and _earth.material_override is ShaderMaterial:
		(_earth.material_override as ShaderMaterial).set_shader_parameter("cloud_amount", 0.55 if enabled else 0.0)


func _rebuild_markers() -> void:
	if _marker_root == null:
		return
	_marker_screen.clear()
	for child in _marker_root.get_children():
		child.queue_free()
	var points: Array = []
	for exhibit in _exhibits:
		var location: Dictionary = exhibit.get("location", {})
		points.append({
			"id": str(exhibit.get("id", "")),
			"lat": float(location.get("lat", 0.0)),
			"lon": float(location.get("lon", 0.0)),
			"label": str(exhibit.get("title", "")),
			"precision_km": float(location.get("precision_km", 0.0)),
			"category": str(exhibit.get("category", "place")),
			"theme": str(exhibit.get("theme", "documented_object")),
		})
	var view_dir := AtlasMath.lonlat_to_unit(lat, lon)
	var clusters := MarkerCluster.build(points, view_dir, _cluster_rule)
	for cluster in clusters:
		_add_marker_node(cluster, points)


func _add_marker_node(cluster: Dictionary, points: Array) -> void:
	var count := int(cluster["count"])
	var dir := AtlasMath.lonlat_to_unit(float(cluster["lat"]), float(cluster["lon"]))
	var root := Node3D.new()
	_marker_root.add_child(root)
	root.position = dir * (GLOBE_RADIUS * 1.02)
	root.look_at(Vector3.ZERO, Vector3.UP)

	var pin := MeshInstance3D.new()
	var sphere := SphereMesh.new()
	sphere.radius = 0.085 if count == 1 else 0.13
	sphere.height = sphere.radius * 2.0
	sphere.radial_segments = 12
	sphere.rings = 6
	pin.mesh = sphere
	var material := StandardMaterial3D.new()
	material.albedo_color = _colour_for(cluster, points) if count == 1 else Color(0.55, 0.85, 1.0)
	material.emission_enabled = true
	material.emission = material.albedo_color
	material.emission_energy_multiplier = 1.6
	material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	pin.material_override = material
	pin.layers = LAYER_GLOBE
	root.add_child(pin)

	var label := Label3D.new()
	label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	label.no_depth_test = false
	label.fixed_size = false
	label.pixel_size = 0.0035
	label.font_size = 42
	label.outline_size = 12
	label.modulate = Color(0.93, 0.96, 1.0)
	label.outline_modulate = Color(0.02, 0.03, 0.05, 0.9)
	label.text = str(count) if count > 1 else str(_label_for(cluster, points))
	label.position = Vector3(0.0, 0.35, 0.0)
	label.layers = LAYER_GLOBE
	root.add_child(label)

	_marker_screen.append({"ids": cluster["ids"], "count": count, "node": root})


## Colour by kind: an exhibit takes the colour of its main claim type, a place
## takes the neutral marker colour, and anything else stays readable.
func _colour_for(cluster: Dictionary, points: Array) -> Color:
	for point in points:
		if str(point.get("id", "")) != str((cluster.get("ids", []) as Array)[0]):
			continue
		if str(point.get("category", "place")) == "exhibit":
			return AppTheme.type_color(str(point.get("theme", "documented_object")))
		return Color(1.0, 0.86, 0.72)
	return Color(1.0, 0.82, 0.42)


func _label_for(cluster: Dictionary, points: Array) -> String:
	for point in points:
		if point["id"] == cluster["ids"][0]:
			return str(point["label"])
	return ""


func _update_marker_screen() -> void:
	for entry in _marker_screen:
		var node: Node3D = entry["node"]
		if not is_instance_valid(node):
			continue
		entry["screen"] = camera.unproject_position(node.global_position)
		entry["behind"] = camera.is_position_behind(node.global_position)


# --- input ------------------------------------------------------------------

func _unhandled_input(event: InputEvent) -> void:
	if not is_visible_in_tree() or camera == null or not camera.current:
		return
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT:
			if mb.pressed:
				_dragging = true
				_drag_distance = 0.0
				_drag_velocity = Vector2.ZERO
			else:
				var now := Time.get_ticks_msec()
				var was_double := now - _last_click_ms < 320 and mb.position.distance_to(_last_click_pos) < 14.0
				if _dragging and _drag_distance < 6.0:
					var hit := _try_pick(mb.position)
					if was_double and not hit:
						# Double-click zooms to the next step, eased, so it feels like
						# moving closer rather than teleporting.
						fly_to(lat, lon, distance * 0.68, 0.55)
				_last_click_ms = now
				_last_click_pos = mb.position
				_dragging = false
		elif mb.button_index == MOUSE_BUTTON_WHEEL_UP and mb.pressed:
			fly_to(lat, lon, distance * 0.88, 0.25)
		elif mb.button_index == MOUSE_BUTTON_WHEEL_DOWN and mb.pressed:
			fly_to(lat, lon, distance * 1.14, 0.25)
	elif event is InputEventMouseMotion and _dragging:
		var mm := event as InputEventMouseMotion
		_drag_distance += mm.relative.length()
		_drag_velocity = mm.relative
		lat += mm.relative.y * 0.18
		lon -= mm.relative.x * 0.18
		_apply_view()
		_marker_dirty = true
		_marker_age = 0.06
	elif event is InputEventKey and event.pressed and not event.echo:
		var key := (event as InputEventKey).keycode
		match key:
			KEY_LEFT:
				lon -= 4.0
				_apply_view()
				_rebuild_markers()
			KEY_RIGHT:
				lon += 4.0
				_apply_view()
				_rebuild_markers()
			KEY_UP:
				lat += 3.0
				_apply_view()
				_rebuild_markers()
			KEY_DOWN:
				lat -= 3.0
				_apply_view()
				_rebuild_markers()
			KEY_EQUAL, KEY_PLUS, KEY_PAGEUP:
				fly_to(lat, lon, distance * 0.85, 0.2)
			KEY_MINUS, KEY_PAGEDOWN:
				fly_to(lat, lon, distance * 1.18, 0.2)
			KEY_R:
				reset_view()
			KEY_W:
				lat += 2.0
				_apply_view()
				_marker_dirty = true
				_marker_age = 0.06
			KEY_S:
				lat -= 2.0
				_apply_view()
				_marker_dirty = true
				_marker_age = 0.06
			KEY_A:
				lon -= 3.0
				_apply_view()
				_marker_dirty = true
				_marker_age = 0.06
			KEY_D:
				lon += 3.0
				_apply_view()
				_marker_dirty = true
				_marker_age = 0.06


## Returns true when the click hit a marker or a route.
func _try_pick(mouse_position: Vector2) -> bool:
	_update_marker_screen()
	var best: Variant = null
	var best_distance := 30.0
	for entry in _marker_screen:
		if entry.get("behind", false) or not entry.has("screen"):
			continue
		var d: float = (entry["screen"] as Vector2).distance_to(mouse_position)
		if d < best_distance:
			best_distance = d
			best = entry
	if best != null:
		var ids: Array = best["ids"]
		if ids.size() == 1:
			marker_activated.emit(str(ids[0]))
		else:
			var first := str(ids[0])
			marker_activated.emit(first)
		return true
	if _routes != null:
		var route_id := _routes.pick(mouse_position, camera)
		if not route_id.is_empty():
			route_activated.emit(route_id)
			return true
	return false


func _process(delta: float) -> void:
	if not is_visible_in_tree() or camera == null or not camera.current:
		return
	_update_marker_screen()
	_poll_gamepad(delta)
	if not _dragging and _drag_velocity.length() > 0.05:
		# Damped inertial orbit: the map keeps turning briefly after a flick.
		lat += _drag_velocity.y * delta * 12.0
		lon -= _drag_velocity.x * delta * 12.0
		_drag_velocity *= 0.86
		_apply_view()
		_marker_dirty = true
	if _marker_dirty and _marker_age > 0.06:
		_marker_age = 0.0
		_marker_dirty = false
		_rebuild_markers()
	_marker_age += delta


## Left stick orbits, triggers zoom, the d-pad pans. Polling beats an action map
## here because the project has no input map to keep in sync.
func _poll_gamepad(_delta: float) -> void:
	if not Input.get_connected_joypads().size() > 0:
		return
	var stick := Vector2(Input.get_joy_axis(0, JOY_AXIS_LEFT_X), Input.get_joy_axis(0, JOY_AXIS_LEFT_Y))
	if stick.length() > 0.18:
		lon -= stick.x * 2.2
		lat += stick.y * 1.6
		_apply_view()
		_marker_dirty = true
	var zoom := Input.get_joy_axis(0, JOY_AXIS_TRIGGER_RIGHT) - Input.get_joy_axis(0, JOY_AXIS_TRIGGER_LEFT)
	if absf(zoom) > 0.2:
		distance = clampf(distance * (1.0 - zoom * 0.02), MIN_DISTANCE, MAX_DISTANCE)
		_apply_view()
