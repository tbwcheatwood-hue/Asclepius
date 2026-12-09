class_name TestOcean
extends RefCounted

## The cached ocean-cost grid, the globe overlay that draws it and the
## diffusion model that reads it.

func run(t: AtlasTestContext) -> void:
	t.begin("ocean")

	# A synthetic mask: the west half is ocean, the east half is land.
	var image := Image.create(8, 4, false, Image.FORMAT_L8)
	for y in 4:
		for x in 8:
			image.set_pixel(x, y, Color(1.0, 1.0, 1.0) if x < 4 else Color(0.0, 0.0, 0.0))
	var grid := OceanCostGrid.from_image(image, 8, 4)
	t.equal(grid.cols, 8, "the grid keeps the requested column count")
	t.equal(grid.rows, 4, "the grid keeps the requested row count")
	t.truthy(grid.is_ready(), "a sampled mask gives a ready grid")
	t.check(grid.value_at(0.0, -90.0) > 0.9, "the west half of the test mask samples as ocean")
	t.check(grid.value_at(0.0, 90.0) < 0.1, "the east half of the test mask samples as land")
	t.check(absf(grid.cost(0.0, -90.0) - OceanCostGrid.WATER_COST) < 0.2, "an ocean cell costs the full water cost")
	t.check(absf(grid.cost(0.0, 90.0) - OceanCostGrid.LAND_COST) < 0.2, "a land cell costs the land cost")
	t.check(grid.value_at(90.0, -90.0) >= 0.0 and grid.value_at(90.0, -90.0) <= 1.0, "the pole is inside the grid")

	var texture := grid.texture()
	t.truthy(texture != null, "the grid builds an overlay texture")
	t.equal(texture.get_width(), 8, "the overlay texture is as wide as the grid")
	t.equal(texture.get_height(), 4, "the overlay texture is as tall as the grid")
	t.truthy(grid.texture() == texture, "the overlay texture is cached after the first build")

	var empty := OceanCostGrid.from_image(null, 8, 4)
	t.falsy(empty.is_ready(), "a missing mask gives no grid")
	t.equal(empty.value_at(0.0, 0.0), 0.0, "an empty grid reports no water")
	t.truthy(empty.texture() == null, "an empty grid has no overlay texture")

	var shared := OceanCostGrid.shared()
	t.truthy(shared.is_ready(), "the shipped ocean mask loads into the shared grid")
	t.equal(shared.cols, OceanCostGrid.DEFAULT_COLS, "the shared grid uses the default column count")
	t.equal(shared.rows, OceanCostGrid.DEFAULT_ROWS, "the shared grid uses the default row count")
	t.check(shared.mean_water() > 0.4 and shared.mean_water() < 0.95, "the shared grid is mostly water (%.2f)" % shared.mean_water())
	t.check(shared.land_fraction() > 0.05, "the shared grid keeps some land")
	t.truthy(OceanCostGrid.shared() == shared, "the shared grid is loaded once and reused")

	# Water as a barrier in the diffusion model.
	var ocean_point := {"lat": 0.0, "lon": -90.0}
	var land_point := {"lat": 0.0, "lon": 90.0}
	t.equal(DiffusionModel.crossing_weight(ocean_point, ocean_point, grid, 1.0), 0.0,
		"a crossing over open water is blocked at a full barrier")
	t.equal(DiffusionModel.crossing_weight(land_point, land_point, grid, 1.0), 1.0,
		"a crossing over land is never damped")
	t.equal(DiffusionModel.crossing_weight(ocean_point, ocean_point, grid, 0.0), 1.0,
		"a barrier of zero leaves contact unchanged")
	var half := DiffusionModel.crossing_weight(ocean_point, ocean_point, grid, 0.5)
	t.check(half > 0.4 and half < 0.6, "a half barrier keeps about half the contact (%.2f)" % half)

	var sites := DiffusionModel.positions(12, 3)
	t.equal(sites.size(), 12, "the model places one site per person")
	t.check(DiffusionModel.positions(12, 3) == sites, "site placement is reproducible")
	var valid_site := true
	for site in sites:
		if absf(float(site.get("lat", 200.0))) > 90.0 or absf(float(site.get("lon", 400.0))) > 180.0:
			valid_site = false
	t.truthy(valid_site, "every site sits inside the latitude and longitude range")

	var open := DiffusionModel.run({"nodes": 40, "neighbours": 4, "copy_rate": 0.9, "innovation": 0.01, "ocean_barrier": 0.0}, 5, 300)
	var blocked := DiffusionModel.run({"nodes": 40, "neighbours": 4, "copy_rate": 0.9, "innovation": 0.01, "ocean_barrier": 1.0}, 5, 300)
	t.equal(int(open.get("water_contacts", -1)), 0, "with no barrier no crossing is counted")
	t.check(int(blocked.get("water_contacts", 0)) > 0, "with a barrier the model counts crossings over water")
	t.check(JSON.stringify(open.get("series", [])) != JSON.stringify(blocked.get("series", [])), "the barrier changes the run")
	t.equal(float(blocked.get("params", {}).get("ocean_barrier", -1.0)), 1.0, "the result records the barrier with its parameters")
	t.truthy(bool(blocked.get("grid_ready", false)), "the result says the ocean grid was in use")

	# The globe overlay draws the same grid.
	var view := GlobeView.new()
	view._build_overlay()
	t.falsy(view.overlay_enabled(), "the overlay starts off")
	view.set_overlay_grid(grid)
	t.equal(view.overlay_grid_size(), Vector2i(8, 4), "the overlay reports the grid size it draws")
	view.set_overlay_enabled(true)
	t.truthy(view.overlay_enabled(), "the overlay can be turned on")
	t.truthy(view._overlay.visible, "the overlay shell is visible when on")
	var material := view._overlay.material_override as ShaderMaterial
	t.truthy(material != null, "the overlay has a shader material")
	t.truthy(material.get_shader_parameter("cost_tex") is Texture2D, "the overlay material carries the grid texture")
	view.set_overlay_enabled(false)
	t.falsy(view._overlay.visible, "the overlay shell is hidden when off")
	view.free()
