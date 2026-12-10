class_name GlobeMesh
extends RefCounted

## Builds an equirectangular sphere by hand.
##
## SphereMesh's UV layout depends on engine internals, and the globe has to put
## a marker at an exact latitude/longitude. Owning the mesh means the same
## formula places the texture and the markers:
##     u = (lon + 180) / 360        v = (90 - lat) / 180

const RADIUS := 10.0


static func build(radius: float, rings: int, segments: int) -> ArrayMesh:
	var ring_count := maxi(4, rings)
	var seg_count := maxi(8, segments)
	var verts := PackedVector3Array()
	var normals := PackedVector3Array()
	var uvs := PackedVector2Array()
	var indices := PackedInt32Array()

	for ring in ring_count + 1:
		var v := float(ring) / float(ring_count)
		var lat := 90.0 - v * 180.0
		for seg in seg_count + 1:
			var u := float(seg) / float(seg_count)
			var lon := u * 360.0 - 180.0
			var dir := AtlasMath.lonlat_to_unit(lat, lon)
			verts.append(dir * radius)
			normals.append(dir)
			uvs.append(Vector2(u, v))

	var stride := seg_count + 1
	for ring in ring_count:
		for seg in seg_count:
			var a := ring * stride + seg
			var b := a + stride
			# Clockwise seen from outside, which is Godot's front face, so the
			# surface shows its near side and never its back.
			indices.append(a)
			indices.append(a + 1)
			indices.append(b)
			indices.append(a + 1)
			indices.append(b + 1)
			indices.append(b)

	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = verts
	arrays[Mesh.ARRAY_NORMAL] = normals
	arrays[Mesh.ARRAY_TEX_UV] = uvs
	arrays[Mesh.ARRAY_INDEX] = indices

	var mesh := ArrayMesh.new()
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	return mesh
