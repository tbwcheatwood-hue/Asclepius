class_name AtlasMath
extends RefCounted

## Shared date and geography helpers.
##
## Years are signed "historical years" with NO year zero: -1 is 1 BCE,
## 1 is 1 CE. This matches how the exhibit packs are written and stops the
## off-by-one that appears when a timeline treats 0 as a real year.
##
## Longitude is wrapped to [-180, 180). Latitude is clamped to the poles.

const YEAR_MIN := -12000
const YEAR_MAX := 2100


static func is_valid_year(year: int) -> bool:
	return year != 0 and year >= YEAR_MIN and year <= YEAR_MAX


static func format_year(year: int) -> String:
	if not is_valid_year(year):
		return "undated"
	if year < 0:
		return "%d BCE" % -year
	return "%d CE" % year


static func format_range(start_year: int, end_year: int) -> String:
	if start_year == end_year:
		return format_year(start_year)
	var start_text := format_year(start_year)
	var end_text := format_year(end_year)
	if start_year < 0 and end_year > 0:
		return "%s – %s" % [start_text, end_text]
	return "%s – %s" % [start_text, end_text]


## Width of the uncertainty window in years. Used for the timeline bands.
static func range_width(start_year: int, end_year: int) -> int:
	return maxi(0, end_year - start_year)


static func wrap_lon(lon: float) -> float:
	var wrapped := fposmod(lon + 180.0, 360.0) - 180.0
	# -180 and 180 are the same meridian; keep the half-open interval.
	if wrapped == -180.0:
		return 180.0
	return wrapped


## Signed shortest difference from `from_lon` to `to_lon`, in [-180, 180].
static func shortest_lon_delta(from_lon: float, to_lon: float) -> float:
	var delta := wrap_lon(to_lon - from_lon)
	if delta <= -180.0:
		delta += 360.0
	return delta


static func clamp_lat(lat: float) -> float:
	return clampf(lat, -89.5, 89.5)


## Unit direction on a sphere where the equirectangular texture maps
## u = (lon + 180) / 360 and v = (90 - lat) / 180. Matches GlobeMesh.
static func lonlat_to_unit(lat: float, lon: float) -> Vector3:
	var lat_rad := deg_to_rad(clamp_lat(lat))
	var lon_rad := deg_to_rad(wrap_lon(lon))
	var cos_lat := cos(lat_rad)
	return Vector3(cos_lat * sin(lon_rad), sin(lat_rad), cos_lat * cos(lon_rad)).normalized()


static func unit_to_lonlat(dir: Vector3) -> Vector2:
	var d := dir.normalized()
	var lat := rad_to_deg(asin(clampf(d.y, -1.0, 1.0)))
	var lon := rad_to_deg(atan2(d.x, d.z))
	return Vector2(lat, wrap_lon(lon))


## Great-circle distance in kilometres, for "how precise is this place?" labels.
static func great_circle_km(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
	const EARTH_RADIUS_KM := 6371.0
	var p1 := deg_to_rad(lat_a)
	var p2 := deg_to_rad(lat_b)
	var dp := p2 - p1
	var dl := deg_to_rad(shortest_lon_delta(lon_a, lon_b))
	var h := sin(dp * 0.5) * sin(dp * 0.5) + cos(p1) * cos(p2) * sin(dl * 0.5) * sin(dl * 0.5)
	return 2.0 * EARTH_RADIUS_KM * asin(minf(1.0, sqrt(h)))


## Map a year to 0..1 on a timeline that runs from `start_year` to `end_year`.
static func year_to_fraction(year: int, start_year: int, end_year: int) -> float:
	if end_year <= start_year:
		return 0.0
	return clampf(float(year - start_year) / float(end_year - start_year), 0.0, 1.0)


static func fraction_to_year(fraction: float, start_year: int, end_year: int) -> int:
	var raw := float(start_year) + clampf(fraction, 0.0, 1.0) * float(end_year - start_year)
	var year := int(round(raw))
	if year == 0:
		year = 1 if raw > 0.0 else -1
	return clampi(year, start_year, end_year)
