class_name RouteArcs
extends Node3D

## Elevated great-circle routes as ribbons over the globe.
##
## Each route in a pack is a list of [lat, lon] points. This node samples a
## great circle between each pair, lifts the path above the surface, and draws
## it with a travelling pulse. A route fades out when the active timeline year
## is outside its date window, so the map answers "what was linked when?".
##
## It is still not a voyage record: a route is a stated link between places, and
## the app labels it that way everywhere.

signal route_activated(route_id: String)

const RADIUS := 10.0
const LIFT := 0.16

var routes: Array = []
var year := 1200
var visible_routes := true

var _materials := {}
var _samples := {}
var _meshes := {}
var _camera: Camera3D


func setup(camera_node: Camera3D) -> void:
	_camera = camera_node


func set_routes(new_routes: Array) -> void:
	routes = new_routes
	_rebuild()


func set_year(new_year: int) -> void:
	year = new_year
	_apply_visibility()


func set_visible_routes(enabled: bool) -> void:
	visible_routes = enabled
	_apply_visibility()


func route_count() -> int:
	return routes.size()


func is_route_active(route: Dictionary) -> bool:
	var range_data: Dictionary = route.get("date_range", {})
	if range_data.is_empty() or not range_data.has("start"):
		return true
	var start := int(range_data.get("start", 0))
	var end := int(range_data.get("end", 0))
	# A route is shown while its window overlaps the selected year, with a small
	# margin so a single-year route does not blink in and out.
	return year >= start - 60 and year <= end + 60


func _rebuild() -> void:
	for child in get_children():
		child.queue_free()
	_materials.clear()
	_samples.clear()
	_meshes.clear()
	for route in routes:
		var route_id := str(route.get("id", ""))
		var points: Array = route.get("points", [])
		if points.size() < 2:
			continue
		var samples: Array = _sample_route(points)
		_samples[route_id] = samples
		var mesh_instance := MeshInstance3D.new()
		mesh_instance.name = "Route_%s" % route_id
		mesh_instance.layers = 1
		mesh_instance.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		var material := ShaderMaterial.new()
		var shader := load("res://src/globe/shaders/route_arc.gdshader")
		if shader != null:
			material.shader = shader
		var kind := str(route.get("kind", "overland"))
		var colour := Color(0.42, 0.88, 0.62) if kind == "overland" else Color(0.36, 0.72, 1.0)
		material.set_shader_parameter("route_color", colour)
		material.set_shader_parameter("dashed", 0.0 if kind == "overland" else 0.35)
		material.set_shader_parameter("pulse_speed", 0.11 if kind == "overland" else 0.16)
		mesh_instance.material_override = material
		mesh_instance.mesh = _build_ribbon(samples)
		add_child(mesh_instance)
		_materials[route_id] = material
		_meshes[route_id] = mesh_instance
	_apply_visibility()


func _apply_visibility() -> void:
	for route in routes:
		var route_id := str(route.get("id", ""))
		if not _meshes.has(route_id):
			continue
		var active := visible_routes and is_route_active(route)
		var mesh_instance: MeshInstance3D = _meshes[route_id]
		mesh_instance.visible = active
		var material: ShaderMaterial = _materials[route_id]
		material.set_shader_parameter("alpha", 0.85 if active else 0.0)


## Samples the path in world space: a great circle between each pair, lifted by
## a sine profile so the middle of a long arc clears the surface.
func _sample_route(points: Array) -> Array:
	var out: Array = []
	var total_segments := points.size() - 1
	for index in total_segments:
		var a: Array = points[index]
		var b: Array = points[index + 1]
		var start := AtlasMath.lonlat_to_unit(float(a[0]), float(a[1]))
		var end := AtlasMath.lonlat_to_unit(float(b[0]), float(b[1]))
		var steps := 26
		for step in steps + 1:
			if index > 0 and step == 0:
				continue
			var t := float(step) / float(steps)
			var dir := start.slerp(end, t).normalized()
			var lift := sin(t * PI) * LIFT
			var global_t := (float(index) + t) / float(maxi(1, total_segments))
			out.append({"position": dir * (RADIUS + lift), "along": global_t})
	return out


func _build_ribbon(samples: Array) -> ArrayMesh:
	var verts := PackedVector3Array()
	var normals := PackedVector3Array()
	var uvs := PackedVector2Array()
	var indices := PackedInt32Array()
	if samples.size() < 2:
		return ArrayMesh.new()
	var width := 0.035
	for i in samples.size():
		var entry: Dictionary = samples[i]
		var pos: Vector3 = entry["position"]
		var next: Vector3 = samples[mini(i + 1, samples.size() - 1)]["position"]
		var prev: Vector3 = samples[maxi(i - 1, 0)]["position"]
		var tangent := (next - prev).normalized()
		if tangent.length() < 0.001:
			tangent = Vector3.UP.cross(pos).normalized()
		var normal := pos.normalized()
		var side := tangent.cross(normal).normalized() * width
		verts.append(pos - side)
		verts.append(pos + side)
		normals.append(normal)
		normals.append(normal)
		var along := float(entry["along"])
		uvs.append(Vector2(along, 0.0))
		uvs.append(Vector2(along, 1.0))
	for i in samples.size() - 1:
		var base := i * 2
		indices.append(base)
		indices.append(base + 1)
		indices.append(base + 2)
		indices.append(base + 1)
		indices.append(base + 3)
		indices.append(base + 2)
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = verts
	arrays[Mesh.ARRAY_NORMAL] = normals
	arrays[Mesh.ARRAY_TEX_UV] = uvs
	arrays[Mesh.ARRAY_INDEX] = indices
	var mesh := ArrayMesh.new()
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	return mesh


## Screen-space picking against the sampled path, so a click on the ribbon opens
## the route card. Ramer-free: nearest sample within 14 px wins.
func pick(screen_position: Vector2, camera: Camera3D) -> String:
	if camera == null or not visible_routes:
		return ""
	var best := ""
	var best_distance := 14.0
	for route in routes:
		if not is_route_active(route):
			continue
		var route_id := str(route.get("id", ""))
		var samples: Array = _samples.get(route_id, [])
		for entry in samples:
			var world: Vector3 = (entry as Dictionary)["position"]
			if camera.is_position_behind(world):
				continue
			var screen := camera.unproject_position(world)
			var distance := screen.distance_to(screen_position)
			if distance < best_distance:
				best_distance = distance
				best = route_id
	return best
