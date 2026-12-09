class_name TestAtlasMath
extends RefCounted

## Dates without a year zero, the date line, the poles, and camera intervals.


func run(t: AtlasTestContext) -> void:
	t.begin("atlas_math")

	t.falsy(AtlasMath.is_valid_year(0), "year 0 is not a valid historical year")
	t.truthy(AtlasMath.is_valid_year(-1), "1 BCE is valid")
	t.truthy(AtlasMath.is_valid_year(1), "1 CE is valid")
	t.equal(AtlasMath.format_year(-1), "1 BCE", "negative year formats as BCE")
	t.equal(AtlasMath.format_year(1), "1 CE", "positive year formats as CE")
	t.equal(AtlasMath.format_year(0), "undated", "year 0 is refused")

	t.equal(AtlasMath.wrap_lon(0.0), 0.0, "zero longitude stays zero")
	t.equal(AtlasMath.wrap_lon(181.0), -179.0, "181 E wraps to 179 W")
	t.equal(AtlasMath.wrap_lon(-181.0), 179.0, "181 W wraps to 179 E")
	t.equal(AtlasMath.wrap_lon(540.0), 180.0, "540 wraps to the date line")
	t.equal(AtlasMath.wrap_lon(-540.0), 180.0, "-540 wraps to the date line")

	t.equal(AtlasMath.shortest_lon_delta(179.0, -179.0), 2.0, "crossing the date line is 2 degrees, not 358")
	t.equal(AtlasMath.shortest_lon_delta(-179.0, 179.0), -2.0, "the reverse crossing is negative")

	t.equal(AtlasMath.clamp_lat(95.0), 89.5, "north pole is clamped")
	t.equal(AtlasMath.clamp_lat(-95.0), -89.5, "south pole is clamped")

	var fiji := AtlasMath.lonlat_to_unit(-17.8, 178.0)
	var back := AtlasMath.unit_to_lonlat(fiji)
	t.equal(round(back.x * 10.0) / 10.0, -17.8, "latitude round-trips through the unit sphere")
	t.equal(round(back.y * 10.0) / 10.0, 178.0, "longitude round-trips through the unit sphere")
	t.equal(fiji.length(), 1.0, "the unit vector has length 1")

	var zero := AtlasMath.lonlat_to_unit(0.0, 0.0)
	t.equal(round(zero.z * 100.0) / 100.0, 1.0, "0,0 points along +Z, matching the mesh UV origin")

	t.equal(AtlasMath.year_to_fraction(-6000, -6000, 1900), 0.0, "start of the timeline is 0")
	t.equal(AtlasMath.year_to_fraction(1900, -6000, 1900), 1.0, "end of the timeline is 1")
	t.equal(AtlasMath.fraction_to_year(0.0, -6000, 1900), -6000, "fraction 0 is the start year")
	var near_zero := AtlasMath.fraction_to_year(0.6, -1, 1)
	t.check(near_zero != 0, "fraction_to_year never returns year 0")
	t.check(near_zero == 1, "the step across 1 BCE/1 CE is one year")

	var km := AtlasMath.great_circle_km(0.0, 179.0, 0.0, -179.0)
	t.check(km > 200.0 and km < 260.0, "2 degrees on the equator is about 222 km (got %.1f)" % km)
