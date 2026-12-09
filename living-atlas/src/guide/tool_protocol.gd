class_name ToolProtocol
extends RefCounted

## A strict, small tool protocol for the guide.
##
## A model may ask the app to do six things. Every request is parsed here,
## checked against the loaded packs, and only then executed by the guide
## controller. A model cannot invent a site, a year window that is out of range,
## or a tool that is not on this list. Anything that fails validation is shown
## to the learner as a refused action, never run and never hidden.

const MAX_CALLS := 4
const TOOL_SPECS := {
	"fly_to": {"args": ["site_id"], "summary": "move the camera to a place in the packs"},
	"set_year": {"args": ["year"], "summary": "move the timeline to one year"},
	"set_era_window": {"args": ["start_year", "end_year"], "summary": "set a start and end year"},
	"open_artifact": {"args": ["artifact_id"], "summary": "open an object in the gallery"},
	"compare_artifacts": {"args": ["id_a", "id_b"], "summary": "compare two artifacts or exhibits"},
	"run_lab_preset": {"args": ["preset_id"], "summary": "run a lab preset from a pack"},
	"toggle_map_mode": {"args": ["mode"], "summary": "switch between the globe and the flat map"},
}


## The prompt text that teaches the protocol to a model. Kept next to the parser
## so the two cannot drift apart.
static func prompt_text() -> String:
	var lines := PackedStringArray()
	lines.append("You may request at most %d actions. Put each one in a fenced json block like:" % MAX_CALLS)
	lines.append("```json")
	lines.append("{\"tool\": \"fly_to\", \"args\": {\"site_id\": \"place_fiji\"}}")
	lines.append("```")
	lines.append("Available tools:")
	var names: Array = TOOL_SPECS.keys()
	names.sort()
	for name in names:
		lines.append("- %s(%s): %s" % [name, ", ".join((TOOL_SPECS[name] as Dictionary)["args"]),
			str((TOOL_SPECS[name] as Dictionary)["summary"])])
	lines.append("Use only ids that appear in the exhibit context. If you do not know an id, do not call a tool.")
	return "\n".join(lines)


## Parses fenced JSON blocks out of a streamed answer. Returns
## {calls, errors, text} where `text` is the answer with the blocks removed.
static func parse(text: String) -> Dictionary:
	var calls: Array = []
	var errors: Array = []
	var remaining := ""
	var cursor := 0
	var source := text
	while cursor < source.length():
		var open := source.find("```", cursor)
		if open < 0:
			remaining += source.substr(cursor)
			break
		remaining += source.substr(cursor, open - cursor)
		var close := source.find("```", open + 3)
		if close < 0:
			# An unterminated block is not a tool call; keep the text as prose.
			remaining += source.substr(open)
			break
		var body := source.substr(open + 3, close - open - 3)
		body = body.strip_edges()
		if body.to_lower().begins_with("json"):
			body = body.substr(4).strip_edges()
		var json := JSON.new()
		var parsed: Variant = json.data if json.parse(body) == OK else null
		if parsed == null:
			# A fenced block that is not JSON is code the learner can see; keep it.
			remaining += source.substr(open, close - open + 3)
		else:
			var found := _as_calls(parsed)
			for call in found:
				if calls.size() >= MAX_CALLS:
					errors.append("only %d actions are allowed per answer" % MAX_CALLS)
					break
				calls.append(call)
		cursor = close + 3
	return {"calls": calls, "errors": errors, "text": remaining.strip_edges()}


static func _as_calls(parsed: Variant) -> Array:
	var calls: Array = []
	if parsed is Array:
		for entry in parsed:
			calls.append_array(_as_calls(entry))
		return calls
	if not (parsed is Dictionary):
		return calls
	var dict: Dictionary = parsed
	if dict.has("calls") and dict["calls"] is Array:
		for entry in dict["calls"]:
			calls.append_array(_as_calls(entry))
		return calls
	# OpenAI-style tool call, for providers that return that shape.
	if dict.has("function") and dict["function"] is Dictionary:
		var function: Dictionary = dict["function"]
		var name := str(function.get("name", ""))
		var args: Variant = function.get("arguments", {})
		if args is String:
			args = JSON.parse_string(str(args)) if not str(args).strip_edges().is_empty() else {}
		calls.append({"tool": name, "args": args if args is Dictionary else {}, "source": "native"})
		return calls
	if dict.has("tool"):
		var tool_name := str(dict.get("tool", ""))
		var tool_args: Variant = dict.get("args", {})
		calls.append({"tool": tool_name, "args": tool_args if tool_args is Dictionary else {}, "source": "fenced"})
	return calls


## Checks one call against the packs. Returns {ok, reason, label, action}.
## The `action` is what the controller may execute: {route, patch} or {lab_preset}
## or {map_mode}. Nothing else is ever returned.
static func validate(call: Dictionary, db: ContentDB) -> Dictionary:
	var tool_name := str(call.get("tool", ""))
	if not TOOL_SPECS.has(tool_name):
		return {"ok": false, "reason": "unknown tool '%s'" % tool_name}
	var args: Dictionary = call.get("args", {})
	match tool_name:
		"fly_to":
			var site_id := str(args.get("site_id", ""))
			if site_id.is_empty():
				return {"ok": false, "reason": "fly_to needs site_id"}
			if db.places.has(site_id):
				var place := db.get_place(site_id)
				return {"ok": true, "label": "Flew to %s" % str(place.get("label", site_id)),
					"action": {"kind": "route", "route": "globe", "patch": {"fly_to": {
						"lat": float(place.get("lat", 0.0)), "lon": float(place.get("lon", 0.0)), "distance": 22.0}}}}
			if db.exhibits.has(site_id):
				var exhibit := db.get_exhibit(site_id)
				return {"ok": true, "label": "Opened %s" % str(exhibit.get("title", site_id)),
					"action": {"kind": "route", "route": "museum", "patch": {"exhibit_id": site_id}}}
			return {"ok": false, "reason": "no place or exhibit with id '%s'" % site_id}
		"set_year":
			var year := int(args.get("year", 0))
			if not AtlasMath.is_valid_year(year):
				return {"ok": false, "reason": "year %d is outside the range or is year zero" % year}
			return {"ok": true, "label": "Moved to %s" % AtlasMath.format_year(year),
				"action": {"kind": "year", "year": year}}
		"set_era_window":
			var start := int(args.get("start_year", 0))
			var end := int(args.get("end_year", 0))
			if not AtlasMath.is_valid_year(start) or not AtlasMath.is_valid_year(end):
				return {"ok": false, "reason": "the era window contains an invalid year"}
			if start > end:
				return {"ok": false, "reason": "the era window starts after it ends"}
			return {"ok": true, "label": "Window %s" % AtlasMath.format_range(start, end),
				"action": {"kind": "window", "start": start, "end": end}}
		"open_artifact":
			var artifact_id := str(args.get("artifact_id", ""))
			for exhibit_id in db.exhibit_ids():
				var media_list: Array = db.get_exhibit(str(exhibit_id)).get("media", [])
				for media in media_list:
					if str((media as Dictionary).get("id", "")) == artifact_id:
						return {"ok": true, "label": "Opened %s" % str((media as Dictionary).get("title", artifact_id)),
							"action": {"kind": "route", "route": "museum", "patch": {
								"exhibit_id": str(exhibit_id), "active_media_id": artifact_id}}}
			if db.exhibits.has(artifact_id):
				return {"ok": false, "reason": "'%s' is an exhibit, not an object; use fly_to" % artifact_id}
			return {"ok": false, "reason": "no object with id '%s' in the active packs" % artifact_id}
		"compare_artifacts":
			var id_a := str(args.get("id_a", ""))
			var id_b := str(args.get("id_b", ""))
			if id_a.is_empty() or id_b.is_empty():
				return {"ok": false, "reason": "compare_artifacts needs id_a and id_b"}
			if not _known_exhibit_or_media(db, id_a) or not _known_exhibit_or_media(db, id_b):
				return {"ok": false, "reason": "both ids must exist in the active packs"}
			return {"ok": true, "label": "Compared %s and %s" % [id_a, id_b],
				"action": {"kind": "compare", "a": id_a, "b": id_b}}
		"run_lab_preset":
			var preset_id := str(args.get("preset_id", ""))
			if not db.lab_presets.has(preset_id):
				return {"ok": false, "reason": "no lab preset with id '%s'" % preset_id}
			var preset := db.get_lab_preset(preset_id)
			return {"ok": true, "label": "Ran the %s preset" % str(preset.get("label", preset_id)),
				"action": {"kind": "lab_preset", "preset_id": preset_id}}
		"toggle_map_mode":
			var mode := str(args.get("mode", ""))
			if not ["globe", "map"].has(mode):
				return {"ok": false, "reason": "mode must be 'globe' or 'map'"}
			return {"ok": true, "label": "Switched to the %s" % ("flat map" if mode == "map" else "globe"),
				"action": {"kind": "map_mode", "mode": mode}}
	return {"ok": false, "reason": "unknown tool '%s'" % tool_name}


static func _known_exhibit_or_media(db: ContentDB, id: String) -> bool:
	if db.exhibits.has(id):
		return true
	for exhibit_id in db.exhibit_ids():
		for media in db.get_exhibit(str(exhibit_id)).get("media", []):
			if str((media as Dictionary).get("id", "")) == id:
				return true
	return false


## The instruction block appended to the system prompt. It never includes ids
## the learner cannot already see.
static func system_rules() -> String:
	return "\n\nYou may also ask the app to move, using only these actions:\n" + prompt_text()
