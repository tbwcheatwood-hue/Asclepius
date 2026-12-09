class_name MarkerCluster
extends RefCounted

## Groups map markers when the camera is far away, so the globe stays readable
## and 40 labels do not overlap. Deterministic: same input, same output.

## points: Array of {id: String, lat: float, lon: float}
## view_dir: unit vector from the globe centre toward the camera.
## cluster_degrees: 0 disables clustering; otherwise a lat/lon grid cell size.
static func build(points: Array, view_dir: Vector3, cluster_degrees: float) -> Array:
	var visible: Array = []
	for point in points:
		if not (point is Dictionary):
			continue
		var dir := AtlasMath.lonlat_to_unit(float(point.get("lat", 0.0)), float(point.get("lon", 0.0)))
		if dir.dot(view_dir.normalized()) <= 0.02:
			continue
		visible.append(point)
	if cluster_degrees <= 0.0:
		var singles: Array = []
		for point in visible:
			singles.append({
				"lat": float(point.get("lat", 0.0)),
				"lon": float(point.get("lon", 0.0)),
				"count": 1,
				"ids": [str(point.get("id", ""))],
			})
		return singles

	var cells := {}
	for point in visible:
		var lat := float(point.get("lat", 0.0))
		var lon := AtlasMath.wrap_lon(float(point.get("lon", 0.0)))
		var cell_lat := int(floor((lat + 90.0) / cluster_degrees))
		var cell_lon := int(floor((lon + 180.0) / cluster_degrees))
		var key := Vector2i(cell_lat, cell_lon)
		if not cells.has(key):
			cells[key] = {"lat_sum": 0.0, "lon_sum": 0.0, "count": 0, "ids": []}
		var cell: Dictionary = cells[key]
		cell["lat_sum"] += lat
		cell["lon_sum"] += lon
		cell["count"] += 1
		cell["ids"].append(str(point.get("id", "")))

	var clusters: Array = []
	for key in cells.keys():
		var cell: Dictionary = cells[key]
		var count := int(cell["count"])
		clusters.append({
			"lat": float(cell["lat_sum"]) / float(count),
			"lon": AtlasMath.wrap_lon(float(cell["lon_sum"]) / float(count)),
			"count": count,
			"ids": cell["ids"],
		})
	# Stable order so the same scene draws the same markers in the same order.
	clusters.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		if a["lat"] == b["lat"]:
			return a["lon"] < b["lon"]
		return a["lat"] < b["lat"])
	return clusters


## Points along a great circle, for drawing an inferred connection.
static func arc_points(lat_a: float, lon_a: float, lat_b: float, lon_b: float, steps: int) -> Array:
	var start := AtlasMath.lonlat_to_unit(lat_a, lon_a)
	var end := AtlasMath.lonlat_to_unit(lat_b, lon_b)
	var points: Array = []
	var count := maxi(2, steps)
	for i in count + 1:
		var t := float(i) / float(count)
		var dir := start.slerp(end, t).normalized()
		points.append(dir)
	return points
