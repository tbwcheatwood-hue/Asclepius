class_name TestGlobe
extends RefCounted

## Flat-map projection, route windows and marker clustering with categories.
##
## The 2D map must place a point on the same latitude and longitude as the 3D
## globe, and a route must disappear when the year is outside its window.


func run(t: AtlasTestContext) -> void:
	t.begin("globe")

	var map := FlatMap.new()
	map.size = Vector2(1000.0, 600.0)

	for sample in [[0.0, 0.0], [23.6, 120.9], [-17.8, 178.0], [-21.1, -175.2], [64.0, -21.0], [-80.0, 40.0]]:
		var projected := map.project(float(sample[0]), float(sample[1]))
		var back := map.unproject(projected)
		t.check(absf(back.x - float(sample[0])) < 0.6, "latitude survives the round trip at %s" % str(sample))
		t.check(absf(AtlasMath.shortest_lon_delta(float(sample[1]), back.y)) < 0.6,
			"longitude survives the round trip at %s" % str(sample))

	var rect := map._map_rect()
	t.check(map.project(90.0, 0.0).y >= rect.position.y - 0.5, "the north pole maps inside the frame")
	t.check(map.project(-90.0, 0.0).y <= rect.end.y + 0.5, "the south pole maps inside the frame")
	var west := map.project(0.0, -179.0)
	var east := map.project(0.0, 179.0)
	t.check(west.x < east.x, "the date line is not crossed by the projection")
	t.check(absf(map.project(0.0, 180.0).x - map.project(0.0, -180.0).x) < 1.0, "180 and -180 are the same edge")

	var routes := RouteArcs.new()
	routes.set_year(1200)
	var window_route := {"id": "r1", "date_range": {"start": 1000, "end": 1400}, "points": []}
	var late_route := {"id": "r2", "date_range": {"start": 1600, "end": 1900}, "points": []}
	var undated := {"id": "r3", "points": []}
	t.truthy(routes.is_route_active(window_route), "a route inside the window is active")
	t.falsy(routes.is_route_active(late_route), "a route outside the window is inactive")
	t.truthy(routes.is_route_active(undated), "an undated route is always drawn")

	var samples: Array = routes._sample_route([[0.0, 0.0], [0.0, 90.0], [10.0, 100.0]])
	t.check(samples.size() > 40, "a two-leg route is sampled densely")
	t.check(float((samples[0] as Dictionary)["along"]) == 0.0, "the first sample is at the start of the ribbon")
	t.check(float((samples[samples.size() - 1] as Dictionary)["along"]) == 1.0, "the last sample is at the end")
	var rising := false
	for entry in samples:
		if (entry as Dictionary)["position"].length() > RouteArcs.RADIUS + 0.05:
			rising = true
			break
	t.check(rising, "the ribbon is lifted above the surface")

	var points: Array = [
		{"id": "a", "lat": 10.0, "lon": 170.0, "category": "exhibit"},
		{"id": "b", "lat": -17.0, "lon": 178.0, "category": "place"},
		{"id": "c", "lat": -18.0, "lon": 179.0, "category": "place"},
	]
	var clusters := MarkerCluster.build(points, AtlasMath.lonlat_to_unit(10.0, 170.0), 8.0)
	t.check(clusters.size() >= 1, "clusters are produced from the visible points")
	var total := 0
	for cluster in clusters:
		total += int(cluster.get("count", 0))
		t.check((cluster.get("ids", []) as Array).size() >= 1, "a cluster names at least one point")
	t.equal(total, points.size(), "each point appears in exactly one cluster")
	var hidden := MarkerCluster.build(points, AtlasMath.lonlat_to_unit(-10.0, -10.0), 8.0)
	var behind := 0
	for cluster in hidden:
		behind += int(cluster.get("count", 0))
	t.check(behind <= 2, "points on the far side are not clustered for the camera")

	# Playback keeps its speed at any frame rate.
	var bar := TimelineBar.new()
	bar.speed = 25.0
	bar.year = 1000
	bar.playing = true
	for i in 60:
		bar._process(1.0 / 60.0)
	t.equal(bar.year, 1025, "25 years per second advances 25 years in 60 frames")
	bar.year = 1000
	bar.speed = 10.0
	for i in 30:
		bar._process(1.0 / 30.0)
	t.equal(bar.year, 1010, "10 years per second advances 10 years in 30 frames")
	bar.year = TimelineBar.END_YEAR - 1
	bar.speed = 100.0
	bar.playing = true
	bar._process(1.0)
	t.equal(bar.year, TimelineBar.END_YEAR, "playback stops at the end of the range")
	t.falsy(bar.playing, "playback stops at the end of the range")
	bar.set_window(-500, 500)
	t.equal(bar.window_start, -500, "the era window is stored for the track")
	bar.free()

	# Region and topic filters reach the markers, not only the status line.
	t.truthy(GlobeController.matches_filter({"category": "exhibit", "region": "pacific", "theme": "language"}, "pacific", "language"), "a matching exhibit passes the filter")
	t.falsy(GlobeController.matches_filter({"category": "exhibit", "region": "pacific", "theme": "language"}, "silk_road", "all"), "a region filter hides another region")
	t.falsy(GlobeController.matches_filter({"category": "exhibit", "region": "pacific", "theme": "language"}, "all", "exchange"), "a topic filter hides another topic")
	t.truthy(GlobeController.matches_filter({"category": "place", "region": "pacific"}, "pacific", "exchange"), "a place has no topic, so a topic filter keeps it")
	t.equal(GlobeController.escape_bbcode("[url=x]a[/url]"), "[lb]url=x]a[lb]/url]", "pack text cannot inject BBCode")
