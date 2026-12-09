class_name LabCSV
extends RefCounted

## CSV export for a model run: model, model version, seed, parameters and every
## output row. One file per run, so a table opened later still says how it was
## produced.

const METRICS := ["expressivity", "transmission_accuracy", "structural_regularity"]


static func header() -> String:
	return "model,model_version,seed,parameters,generation,expressivity,transmission_accuracy,structural_regularity\n"


static func to_csv(result: Dictionary) -> String:
	if not result.has("series"):
		return ""
	var model_id := str(result.get("model_id", "unknown"))
	var version := str(result.get("version", "unknown"))
	var seed_value := str(result.get("seed", ""))
	var params := JSON.stringify(result.get("params", {}), "", true).replace(",", ";").replace("\"", "")
	var lines := PackedStringArray()
	lines.append(header().strip_edges())
	for row in result.get("series", []):
		lines.append("%s,%s,%s,%s,%d,%.6f,%.6f,%.6f" % [
			model_id, version, seed_value, params, int(row.get("generation", 0)),
			float(row.get("expressivity", 0.0)),
			float(row.get("transmission_accuracy", 0.0)),
			float(row.get("structural_regularity", 0.0)),
		])
	return "\n".join(lines) + "\n"


static func write_file(path: String, result: Dictionary) -> Error:
	var csv := to_csv(result)
	if csv.is_empty():
		return ERR_INVALID_DATA
	var file := FileAccess.open(path, FileAccess.WRITE)
	if file == null:
		return FileAccess.get_open_error()
	file.store_string(csv)
	file.close()
	return OK
