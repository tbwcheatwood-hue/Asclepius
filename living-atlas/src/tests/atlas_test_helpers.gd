class_name AtlasTestHelpers
extends RefCounted

## Small shared checks for the suites.


static func all_in_range(series: Array) -> bool:
	for row in series:
		for key in ["expressivity", "transmission_accuracy", "structural_regularity"]:
			var value := float(row.get(key, 0.0))
			if value < 0.0 or value > 1.0:
				return false
	return true
