class_name MuseumView
extends Node3D

## The inspection station.
##
## One documented object, lit properly, with three hotspots. The object is a
## photograph of a museum object, not a 3D scan, and the app says so in the
## panel. The camera orbits a small arc so the surface stays readable.

signal hotspot_activated(hotspot_id: String)
signal view_changed()

const LAYER_MUSEUM := 2
const ORIGIN := Vector3(0.0, -6000.0, 0.0)
const PHOTO_HEIGHT := 3.77
const PHOTO_WIDTH := 2.55
const MIN_DISTANCE := 4.6
const MAX_DISTANCE := 9.5

var camera: Camera3D
var media: Dictionary = {}
var reduced_motion := false

var _photo: MeshInstance3D
var _panel: MeshInstance3D
var _plinth: MeshInstance3D
var _hotspot_root: Node3D
var _hotspots: Array = []
var _lights: Array = []
var _yaw := 0.0
var _pitch := 0.0
var _distance := 7.0
var _dragging := false
var _idle_time := 0.0
var _has_photo := false
var _stage: Node3D
var _stage_label: Label3D
var _model: Node3D
var _model_spin := 0.0
var _scale_bar := true


func _ready() -> void:
	position = ORIGIN
	_build_room()
	_build_camera()
	_build_lights()
	_apply_camera()


func _build_room() -> void:
	_panel = MeshInstance3D.new()
	_panel.name = "BackPanel"
	var panel_mesh := BoxMesh.new()
	panel_mesh.size = Vector3(3.5, 4.85, 0.08)
	_panel.mesh = panel_mesh
	_panel.position = Vector3(0.0, 0.05, -0.16)
	var panel_material := StandardMaterial3D.new()
	panel_material.albedo_color = Color(0.055, 0.062, 0.075)
	panel_material.roughness = 0.92
	panel_material.metallic = 0.0
	_panel.material_override = panel_material
	_panel.layers = LAYER_MUSEUM
	add_child(_panel)

	_photo = MeshInstance3D.new()
	_photo.name = "ObjectPhoto"
	var quad := QuadMesh.new()
	quad.size = Vector2(PHOTO_WIDTH, PHOTO_HEIGHT)
	_photo.mesh = quad
	_photo.position = Vector3(0.0, 0.05, 0.0)
	_photo.layers = LAYER_MUSEUM
	add_child(_photo)

	_plinth = MeshInstance3D.new()
	_plinth.name = "Plinth"
	var plinth_mesh := BoxMesh.new()
	plinth_mesh.size = Vector3(3.1, 0.10, 0.85)
	_plinth.mesh = plinth_mesh
	_plinth.position = Vector3(0.0, -2.10, 0.30)
	var plinth_material := StandardMaterial3D.new()
	plinth_material.albedo_color = Color(0.12, 0.115, 0.105)
	plinth_material.roughness = 0.55
	_plinth.material_override = plinth_material
	_plinth.layers = LAYER_MUSEUM
	add_child(_plinth)

	_hotspot_root = Node3D.new()
	_hotspot_root.name = "Hotspots"
	_hotspot_root.position = Vector3(0.0, 0.05, 0.02)
	add_child(_hotspot_root)

	# The 3D stage is always there. When an exhibit has no cleared object, the
	# stage shows an empty exhibition plinth instead of a broken black room, and
	# the panel says why it is empty.
	_stage = Node3D.new()
	_stage.name = "Stage"
	_stage.position = Vector3(0.0, 0.05, 0.0)
	_stage.visible = false
	add_child(_stage)
	_build_plinth()

	_stage_label = Label3D.new()
	_stage_label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
	_stage_label.pixel_size = 0.0032
	_stage_label.font_size = 40
	_stage_label.outline_size = 10
	_stage_label.modulate = Color(0.92, 0.95, 1.0)
	_stage_label.outline_modulate = Color(0.02, 0.03, 0.05, 0.95)
	_stage_label.position = Vector3(0.0, 1.55, 0.0)
	_stage_label.text = ""
	_stage_label.layers = LAYER_MUSEUM
	_stage.add_child(_stage_label)


func _build_camera() -> void:
	camera = Camera3D.new()
	camera.name = "InspectionCamera"
	camera.fov = 38.0
	camera.near = 0.05
	camera.far = 100.0
	camera.cull_mask = LAYER_MUSEUM
	camera.current = false
	add_child(camera)


func _build_lights() -> void:
	var key := SpotLight3D.new()
	key.name = "KeyLight"
	key.position = Vector3(-2.4, 2.7, 3.2)
	key.light_color = Color(1.0, 0.94, 0.85)
	key.light_energy = 22.0
	key.spot_range = 14.0
	key.spot_angle = 34.0
	key.spot_attenuation = 0.9
	key.light_cull_mask = LAYER_MUSEUM
	key.shadow_enabled = true
	add_child(key)
	key.look_at(global_position + Vector3(0.0, 0.2, 0.0), Vector3.UP)
	_lights.append(key)

	var fill := OmniLight3D.new()
	fill.name = "FillLight"
	fill.position = Vector3(2.5, -0.4, 2.4)
	fill.light_color = Color(0.62, 0.75, 1.0)
	fill.light_energy = 4.5
	fill.omni_range = 9.0
	fill.light_cull_mask = LAYER_MUSEUM
	add_child(fill)
	_lights.append(fill)

	var wash := OmniLight3D.new()
	wash.name = "FrontWash"
	wash.position = Vector3(0.0, 0.6, 2.9)
	wash.light_color = Color(1.0, 0.97, 0.92)
	wash.light_energy = 3.0
	wash.omni_range = 7.0
	wash.light_cull_mask = LAYER_MUSEUM
	add_child(wash)
	_lights.append(wash)

	var rim := OmniLight3D.new()
	rim.name = "RimLight"
	rim.position = Vector3(0.6, 1.9, -2.2)
	rim.light_color = Color(0.85, 0.9, 1.0)
	rim.light_energy = 7.0
	rim.omni_range = 8.0
	rim.light_cull_mask = LAYER_MUSEUM
	add_child(rim)
	_lights.append(rim)


func _build_plinth() -> void:
	var base := MeshInstance3D.new()
	base.name = "PlinthBase"
	var base_mesh := CylinderMesh.new()
	base_mesh.top_radius = 1.05
	base_mesh.bottom_radius = 1.2
	base_mesh.height = 0.16
	base_mesh.radial_segments = 48
	base.mesh = base_mesh
	base.position = Vector3(0.0, -2.05, 0.0)
	var base_material := StandardMaterial3D.new()
	base_material.albedo_color = Color(0.11, 0.105, 0.10)
	base_material.roughness = 0.7
	base.material_override = base_material
	base.layers = LAYER_MUSEUM
	_stage.add_child(base)

	var column := MeshInstance3D.new()
	column.name = "PlinthColumn"
	var column_mesh := BoxMesh.new()
	column_mesh.size = Vector3(1.1, 0.9, 1.1)
	column.mesh = column_mesh
	column.position = Vector3(0.0, -1.55, 0.0)
	var column_material := StandardMaterial3D.new()
	column_material.albedo_color = Color(0.085, 0.09, 0.105)
	column_material.roughness = 0.6
	column.material_override = column_material
	column.layers = LAYER_MUSEUM
	_stage.add_child(column)

	var plaque := MeshInstance3D.new()
	plaque.name = "Plaque"
	var plaque_mesh := BoxMesh.new()
	plaque_mesh.size = Vector3(0.55, 0.16, 0.02)
	plaque.mesh = plaque_mesh
	plaque.position = Vector3(0.0, -1.45, 0.56)
	var plaque_material := StandardMaterial3D.new()
	plaque_material.albedo_color = Color(0.82, 0.75, 0.55)
	plaque_material.emission_enabled = true
	plaque_material.emission = Color(0.55, 0.45, 0.25)
	plaque_material.emission_energy_multiplier = 0.25
	plaque.material_override = plaque_material
	plaque.layers = LAYER_MUSEUM
	_stage.add_child(plaque)


## Loads a real 3D object at runtime when a pack points at one. A pack without
## a model keeps the plinth: the stage is never empty or broken.
func load_model(path: String, height := 2.4) -> bool:
	if _model != null:
		_model.queue_free()
		_model = null
	if path.is_empty() or not FileAccess.file_exists(path):
		return false
	if not path.to_lower().ends_with(".glb") and not path.to_lower().ends_with(".gltf"):
		return false
	var document := GLTFDocument.new()
	var state := GLTFState.new()
	if document.append_from_file(ProjectSettings.globalize_path(path) if path.begins_with("res://") else path, state) != OK:
		return false
	var scene := document.generate_scene(state)
	if scene == null:
		return false
	_model = scene
	_model.name = "ArtifactModel"
	_stage.add_child(_model)
	_fit_model(height)
	return true


func _fit_model(target_height: float) -> void:
	if _model == null:
		return
	var bounds := AABB()
	var first := true
	for child in _model.get_children():
		if child is MeshInstance3D and (child as MeshInstance3D).mesh != null:
			var box: AABB = (child as MeshInstance3D).mesh.get_aabb()
			bounds = box if first else bounds.merge(box)
			first = false
	if first or bounds.size.y <= 0.0001:
		return
	var scale_factor := target_height / bounds.size.y
	_model.scale = Vector3.ONE * scale_factor
	_model.position = Vector3(0.0, -bounds.get_center().y * scale_factor, 0.0)


func set_scale_bar_visible(enabled: bool) -> void:
	_scale_bar = enabled


func scale_bar_visible() -> bool:
	return _scale_bar


## A reference bar in centimetres. The width is derived from the camera
## distance and the field of view, so it changes with zoom instead of lying.
func scale_bar_width_cm(screen_width: float) -> float:
	if camera == null:
		return 10.0
	var visible_height_m := 2.0 * _distance * tan(deg_to_rad(camera.fov) * 0.5)
	var pixels_per_m := screen_width / maxf(0.001, visible_height_m)
	var bar_pixels := screen_width * 0.16
	var centimetres := (bar_pixels / maxf(1.0, pixels_per_m)) * 100.0
	# Round to a readable step: 1, 2, 5, 10, 20, 50 cm.
	var steps := [1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0]
	var chosen: float = steps[steps.size() - 1]
	for step in steps:
		if centimetres <= float(step):
			chosen = float(step)
			break
	return chosen


func set_media(new_media: Dictionary) -> void:
	media = new_media
	_has_photo = false
	_stage_label.text = ""
	_stage.visible = new_media.is_empty() or new_media.has("model_file")
	if _model != null:
		_model.queue_free()
		_model = null
	if media.is_empty():
		_photo.visible = false
		_clear_hotspots()
		return
	if media.has("model_file"):
		load_model(str(media.get("model_file", "")))
	var path := str(media.get("file", ""))
	if path.is_empty() or not ResourceLoader.exists(path):
		_photo.visible = false
		_clear_hotspots()
		return
	var texture := load(path)
	if not (texture is Texture2D):
		_photo.visible = false
		_clear_hotspots()
		return
	var material := StandardMaterial3D.new()
	material.albedo_texture = texture
	material.roughness = 0.62
	material.metallic = 0.0
	material.texture_filter = BaseMaterial3D.TEXTURE_FILTER_LINEAR_WITH_MIPMAPS_ANISOTROPIC
	material.specular_mode = BaseMaterial3D.SPECULAR_SCHLICK_GGX
	# A low emission keeps the label text readable in a dim room, like a lit case.
	material.emission_enabled = true
	material.emission_texture = texture
	material.emission_energy_multiplier = 0.16
	_photo.material_override = material
	_photo.visible = true
	_has_photo = true
	_build_hotspots()
	reset_view()


func _clear_hotspots() -> void:
	for node in _hotspots:
		if is_instance_valid(node["node"]):
			node["node"].queue_free()
	_hotspots.clear()


func _build_hotspots() -> void:
	_clear_hotspots()
	for hotspot in media.get("hotspots", []):
		var pos: Array = hotspot.get("pos", [0.5, 0.5])
		var local := Vector3((float(pos[0]) - 0.5) * PHOTO_WIDTH, (0.5 - float(pos[1])) * PHOTO_HEIGHT, 0.01)
		var node := Node3D.new()
		node.position = local
		node.name = "Hotspot_%s" % str(hotspot.get("id", "?"))
		var ring := MeshInstance3D.new()
		var torus := TorusMesh.new()
		torus.inner_radius = 0.042
		torus.outer_radius = 0.058
		torus.rings = 24
		torus.ring_segments = 8
		ring.mesh = torus
		ring.rotation_degrees = Vector3(90.0, 0.0, 0.0)
		var ring_material := StandardMaterial3D.new()
		ring_material.albedo_color = Color(1.0, 0.80, 0.38, 0.9)
		ring_material.emission_enabled = true
		ring_material.emission = Color(1.0, 0.72, 0.25)
		ring_material.emission_energy_multiplier = 1.4
		ring_material.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		ring.material_override = ring_material
		ring.layers = LAYER_MUSEUM
		node.add_child(ring)
		var label := Label3D.new()
		label.text = str(hotspot.get("marker", "•"))
		label.billboard = BaseMaterial3D.BILLBOARD_ENABLED
		label.no_depth_test = true
		label.pixel_size = 0.0022
		label.font_size = 40
		label.modulate = Color(1.0, 0.9, 0.62)
		label.outline_size = 10
		label.outline_modulate = Color(0.05, 0.04, 0.02, 0.9)
		label.position = Vector3(0.0, 0.10, 0.02)
		label.layers = LAYER_MUSEUM
		node.add_child(label)
		_hotspot_root.add_child(node)
		_hotspots.append({"id": str(hotspot.get("id", "")), "node": node})


func hotspot_screen_positions() -> Array:
	var result: Array = []
	for entry in _hotspots:
		var node: Node3D = entry["node"]
		if not is_instance_valid(node):
			continue
		result.append({
			"id": entry["id"],
			"screen": camera.unproject_position(node.global_position),
			"behind": camera.is_position_behind(node.global_position),
		})
	return result


func set_camera_active(active: bool) -> void:
	camera.current = active
	if active:
		_apply_camera()


func set_reduced_motion(enabled: bool) -> void:
	reduced_motion = enabled
	if enabled:
		_yaw = 0.0
		_pitch = 0.0
		_apply_camera()


func reset_view() -> void:
	_yaw = 0.0
	_pitch = 0.0
	_distance = 7.0
	_apply_camera()


## Moves the camera toward a hotspot so the annotation can be read in place.
func focus_hotspot(hotspot_id: String) -> void:
	for entry in _hotspots:
		if str(entry["id"]) != hotspot_id:
			continue
		var node: Node3D = entry["node"]
		if not is_instance_valid(node):
			return
		var target := node.position
		_yaw = clampf(atan2(target.x, 6.0) * 1.4, -0.42, 0.42)
		_pitch = clampf(-target.y * 0.06, -0.24, 0.24)
		_distance = 5.6
		_apply_camera()
		return


## The panel takes the left third of the window, so aim slightly left of the
## object: the object then sits in the visual centre of the free space.
func _look_target() -> Vector3:
	return global_position + Vector3(-0.55, 0.05, 0.0)


func _apply_camera() -> void:
	if camera == null:
		return
	_yaw = clampf(_yaw, -0.42, 0.42)
	_pitch = clampf(_pitch, -0.24, 0.24)
	_distance = clampf(_distance, MIN_DISTANCE, MAX_DISTANCE)
	var offset := Vector3(
		sin(_yaw) * _distance,
		sin(_pitch) * _distance * 0.8,
		cos(_yaw) * cos(_pitch) * _distance
	)
	camera.position = offset
	camera.look_at(_look_target(), Vector3.UP)
	view_changed.emit()


## Text on the plinth when an exhibit has no cleared object.
func show_stage_label(text: String) -> void:
	if _stage_label != null:
		_stage_label.text = text


func _process(delta: float) -> void:
	if camera == null or not camera.current:
		return
	if _model != null and not reduced_motion:
		# A slow turntable, so a real model can be read from every side.
		_model_spin += delta * 0.22
		_model.rotation.y = _model_spin
	if reduced_motion:
		return
	_idle_time += delta
	# A slow, small drift. It is off in the reduced-motion route.
	if not _dragging:
		var drift := sin(_idle_time * 0.22) * 0.035
		camera.position = Vector3(
			sin(_yaw + drift) * _distance,
			sin(_pitch) * _distance * 0.8,
			cos(_yaw + drift) * cos(_pitch) * _distance
		)
		camera.look_at(_look_target(), Vector3.UP)


func _unhandled_input(event: InputEvent) -> void:
	if camera == null or not camera.current:
		return
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT:
			_dragging = mb.pressed
		elif mb.button_index == MOUSE_BUTTON_WHEEL_UP and mb.pressed:
			_distance *= 0.92
			_apply_camera()
		elif mb.button_index == MOUSE_BUTTON_WHEEL_DOWN and mb.pressed:
			_distance *= 1.08
			_apply_camera()
	elif event is InputEventMouseMotion and _dragging:
		var mm := event as InputEventMouseMotion
		_yaw -= mm.relative.x * 0.0035
		_pitch -= mm.relative.y * 0.0025
		_apply_camera()
	elif event is InputEventKey and event.pressed and not event.echo:
		var key := (event as InputEventKey).keycode
		match key:
			KEY_LEFT:
				_yaw += 0.05
				_apply_camera()
			KEY_RIGHT:
				_yaw -= 0.05
				_apply_camera()
			KEY_UP:
				_pitch += 0.04
				_apply_camera()
			KEY_DOWN:
				_pitch -= 0.04
				_apply_camera()
			KEY_R:
				reset_view()
