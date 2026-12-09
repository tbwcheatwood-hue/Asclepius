class_name StreamParser
extends RefCounted

## Turns stream lines into text. Separate from the network code so it can be
## tested against recorded provider output.

const FORMAT_SSE := "sse"
const FORMAT_NDJSON := "ndjson"


## Returns {"text": String, "done": bool} for one line of a stream.
static func parse_line(line: String, format: String) -> Dictionary:
	var trimmed := line.strip_edges()
	if trimmed.is_empty():
		return {"text": "", "done": false}
	if format == FORMAT_SSE:
		if trimmed.begins_with(":"):
			return {"text": "", "done": false}
		if trimmed.begins_with("event:"):
			return {"text": "", "done": false}
		if trimmed.begins_with("data:"):
			trimmed = trimmed.substr(5).strip_edges()
		if trimmed == "[DONE]":
			return {"text": "", "done": true}
		return _from_json(trimmed, true)
	return _from_json(trimmed, false)


static func _from_json(text: String, openai_shape: bool) -> Dictionary:
	var parsed: Variant = JSON.parse_string(text)
	if not (parsed is Dictionary):
		return {"text": "", "done": false}
	var data: Dictionary = parsed
	if data.has("error"):
		var error_info: Variant = data["error"]
		var message := "provider returned an error"
		if error_info is Dictionary:
			message = str((error_info as Dictionary).get("message", message))
		return {"text": "", "done": true, "error": message}
	if openai_shape:
		var choices: Variant = data.get("choices", [])
		if choices is Array and not (choices as Array).is_empty():
			var choice: Variant = (choices as Array)[0]
			if choice is Dictionary:
				var delta: Variant = (choice as Dictionary).get("delta", {})
				if delta is Dictionary:
					var content: Variant = (delta as Dictionary).get("content", "")
					if content is String:
						return {"text": content, "done": false}
				var finish: Variant = (choice as Dictionary).get("finish_reason", null)
				if finish != null:
					return {"text": "", "done": true}
		return {"text": "", "done": false}
	var message: Variant = data.get("message", {})
	if message is Dictionary:
		return {"text": str((message as Dictionary).get("content", "")), "done": bool(data.get("done", false))}
	return {"text": "", "done": bool(data.get("done", false))}


## Splits a byte buffer into complete lines and keeps the remainder.
static func take_lines(buffer: String) -> Dictionary:
	var lines: Array = []
	var rest := buffer
	while true:
		var index := rest.find("\n")
		if index < 0:
			break
		lines.append(rest.substr(0, index))
		rest = rest.substr(index + 1)
	return {"lines": lines, "rest": rest}
