class_name OceanCostGrid
extends RefCounted

## A cached traversal-cost grid sampled once from the ocean mask.
##
## The shipped mask is 1024x512. Reading it per model step would be slow, so the
## mask is reduced here to a coarse grid of ocean fractions (0 = land, 1 = open
## water). The lab models ask this grid what open water costs between two
## positions, and the globe draws the same grid as an overlay, so the picture
## and the model cannot drift apart.
##
## The mask is a map of water, not a sailing route, a distance or a dated voyage.

const MASK_PATH := "res://assets/earth_ocean_mask.png"
const DEFAULT_COLS := 96
const DEFAULT_ROWS := 48
const LAND_COST := 1.0
const WATER_COST := 6.0

static var _shared: OceanCostGrid

var cols := 0
var rows := 0
var ocean := PackedFloat32Array()
var _texture: ImageTexture


## One grid per run, loaded on first use and reused afterwards.
static func shared() -> OceanCostGrid:
	if _shared == null:
		_shared = load_mask()
	return _shared


## Drops the cached grid. The next call to shared() samples the mask again.
static func reset_shared() -> void:
	_shared = null


static func load_mask(grid_cols := DEFAULT_COLS, grid_rows := DEFAULT_ROWS) -> OceanCostGrid:
	var image := _load_mask_image()
	if image == null:
		return OceanCostGrid.new()
	return from_image(image, grid_cols, grid_rows)


static func _load_mask_image() -> Image:
	var texture := load(MASK_PATH)
	if texture is Texture2D:
		var image := (texture as Texture2D).get_image()
		if image != null and not image.is_empty():
			return image
	if FileAccess.file_exists(MASK_PATH):
		var fallback := Image.load_from_file(MASK_PATH)
		if fallback != null and not fallback.is_empty():
			return fallback
	return null


## Reduces any image to the requested grid. Each cell holds the mean ocean
## coverage of the pixels under it, so a small island fades instead of vanishing.
static func from_image(image: Image, grid_cols := DEFAULT_COLS, grid_rows := DEFAULT_ROWS) -> OceanCostGrid:
	var grid := OceanCostGrid.new()
	if image == null or image.is_empty():
		return grid
	grid.cols = maxi(2, grid_cols)
	grid.rows = maxi(2, grid_rows)
	var scaled := Image.new()
	scaled.copy_from(image)
	if scaled.get_format() != Image.FORMAT_L8:
		scaled.convert(Image.FORMAT_L8)
	scaled.resize(grid.cols, grid.rows, Image.INTERPOLATE_BILINEAR)
	var data := scaled.get_data()
	grid.ocean.resize(grid.cols * grid.rows)
	for index in grid.cols * grid.rows:
		grid.ocean[index] = clampf(float(data[index]) / 255.0, 0.0, 1.0)
	return grid


func is_ready() -> bool:
	return cols > 0 and rows > 0 and not ocean.is_empty()


## Ocean fraction at a position, bilinear across the four nearest cells.
func value_at(lat: float, lon: float) -> float:
	if not is_ready():
		return 0.0
	var u := clampf((AtlasMath.wrap_lon(lon) + 180.0) / 360.0, 0.0, 1.0)
	var v := clampf((90.0 - AtlasMath.clamp_lat(lat)) / 180.0, 0.0, 1.0)
	var x := u * float(cols) - 0.5
	var y := v * float(rows) - 0.5
	var x0 := clampi(floori(x), 0, cols - 1)
	var y0 := clampi(floori(y), 0, rows - 1)
	var x1 := mini(x0 + 1, cols - 1)
	var y1 := mini(y0 + 1, rows - 1)
	var fx := clampf(x - float(x0), 0.0, 1.0)
	var fy := clampf(y - float(y0), 0.0, 1.0)
	var top := lerpf(_cell(x0, y0), _cell(x1, y0), fx)
	var bottom := lerpf(_cell(x0, y1), _cell(x1, y1), fx)
	return lerpf(top, bottom, fy)


func _cell(x: int, y: int) -> float:
	return ocean[clampi(y, 0, rows - 1) * cols + clampi(x, 0, cols - 1)]


## Travel cost at a position. Land is cheap; open water is WATER_COST times it.
func cost(lat: float, lon: float, water_cost := WATER_COST) -> float:
	return lerpf(LAND_COST, maxf(LAND_COST, water_cost), value_at(lat, lon))


func mean_water() -> float:
	if not is_ready():
		return 0.0
	var total := 0.0
	for value in ocean:
		total += value
	return total / float(ocean.size())


func land_fraction() -> float:
	return 0.0 if not is_ready() else 1.0 - mean_water()


## The grid as a texture for the globe overlay: red carries the ocean fraction.
## It is built once and kept, because the grid never changes at runtime.
func texture() -> ImageTexture:
	if _texture != null:
		return _texture
	if not is_ready():
		return null
	var image := Image.create(cols, rows, false, Image.FORMAT_RGBA8)
	for y in rows:
		for x in cols:
			var water := _cell(x, y)
			image.set_pixel(x, y, Color(water, water, water, 1.0))
	_texture = ImageTexture.create_from_image(image)
	return _texture
