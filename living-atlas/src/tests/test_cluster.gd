class_name TestCluster
extends RefCounted

## Marker clustering at a distance, the visible hemisphere, and arcs.


func run(t: AtlasTestContext) -> void:
	t.begin("cluster")

	var points: Array = [
		{"id": "fiji", "lat": -17.8, "lon": 178.0},
		{"id": "tonga", "lat": -21.1, "lon": -175.2},
		{"id": "samoa", "lat": -13.8, "lon": -172.1},
		{"id": "taiwan", "lat": 23.6, "lon": 120.9},
		{"id": "atlantic", "lat": 0.0, "lon": 0.0},
	]
	var fiji_view := AtlasMath.lonlat_to_unit(-17.8, 178.0)
	var singles := MarkerCluster.build(points, fiji_view, 0.0)
	t.equal(singles.size(), 4, "only the visible hemisphere is shown")
	var ids: Array = []
	for cluster in singles:
		ids.append_array(cluster["ids"])
	t.lacks(String(", ").join(ids), "atlantic", "a marker on the far side is hidden")

	var near_count := 0
	for cluster in singles:
		t.equal(cluster.get("count", 0), 1, "with clustering off every marker is its own point")
		near_count += int(cluster["count"])
	t.equal(near_count, 4, "all visible markers are counted")

	var clustered := MarkerCluster.build(points, fiji_view, 40.0)
	var clustered_total := 0
	for cluster in clustered:
		clustered_total += int(cluster["count"])
	t.check(clustered.size() < singles.size(), "a large cluster cell reduces the marker count")
	t.equal(clustered_total, 4, "clustering keeps every visible marker")

	var atlantic_view := MarkerCluster.build(points, AtlasMath.lonlat_to_unit(0.0, 0.0), 0.0)
	t.equal(atlantic_view.size(), 1, "a view over the Atlantic sees only the Atlantic marker")

	var stable_a := MarkerCluster.build(points, fiji_view, 12.0)
	var stable_b := MarkerCluster.build(points, fiji_view, 12.0)
	t.equal(JSON.stringify(stable_a), JSON.stringify(stable_b), "clustering is deterministic")

	var across: Array = [
		{"id": "east", "lat": -17.0, "lon": 179.6},
		{"id": "west", "lat": -17.0, "lon": -179.6},
	]
	var across_view := AtlasMath.lonlat_to_unit(-17.0, 180.0)
	var across_clusters := MarkerCluster.build(across, across_view, 8.0)
	var across_total := 0
	for cluster in across_clusters:
		across_total += int(cluster["count"])
	t.equal(across_total, 2, "both sides of the date line are counted")
	t.check(across_total == 2, "crossing 180 degrees keeps every marker")

	var arc := MarkerCluster.arc_points(23.6, 120.9, -17.8, 178.0, 20)
	t.equal(arc.size(), 21, "an arc has one point per step plus the start")
	t.equal(round((arc[0] as Vector3).length() * 1000.0) / 1000.0, 1.0, "arc points sit on the unit sphere")
	t.equal(round((arc[20] as Vector3).length() * 1000.0) / 1000.0, 1.0, "the last arc point sits on the unit sphere")

	var start := AtlasMath.unit_to_lonlat(arc[0] as Vector3)
	t.equal(round(start.x * 10.0) / 10.0, 23.6, "the arc starts at the source latitude")
	var end := AtlasMath.unit_to_lonlat(arc[20] as Vector3)
	t.equal(round(end.y * 10.0) / 10.0, 178.0, "the arc ends at the target longitude")
