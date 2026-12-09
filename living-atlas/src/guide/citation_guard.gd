class_name CitationGuard
extends RefCounted

## Removes citations the model may have invented.
##
## The guide is told to use [src:ID] tags. This guard checks every tag against
## the source ids the prompt actually contained. Unknown ids are removed and
## reported, so the learner never sees a citation that does not exist.

const TAG_PREFIX := "[src:"


static func validate(text: String, allowed_source_ids: Array) -> Dictionary:
	var allowed := {}
	for id in allowed_source_ids:
		allowed[str(id)] = true
	var used: Array = []
	var dropped: Array = []
	var output := text
	var search_from := 0

	while true:
		var start := output.find(TAG_PREFIX, search_from)
		if start < 0:
			break
		var end := output.find("]", start)
		if end < 0:
			break
		var tag := output.substr(start, end - start + 1)
		var source_id := output.substr(start + TAG_PREFIX.length(), end - start - TAG_PREFIX.length()).strip_edges()
		if allowed.has(source_id):
			if not used.has(source_id):
				used.append(source_id)
			search_from = end + 1
		else:
			if not source_id.is_empty() and not dropped.has(source_id):
				dropped.append(source_id)
			output = output.substr(0, start) + output.substr(end + 1)
			# Collapse the space left behind by the removed tag.
			if start > 0 and start < output.length() and output[start] == " " and output[start - 1] == " ":
				output = output.substr(0, start) + output.substr(start + 1)
			search_from = start
	return {
		"text": output.strip_edges(),
		"used": used,
		"dropped": dropped,
		"clean": dropped.is_empty(),
	}


## True when an answer contains at least one valid citation, or when the guide
## says it does not know. The UI uses this to flag an unsourced answer.
static func is_grounded(result: Dictionary) -> bool:
	if not result.get("used", []).is_empty():
		return true
	var lowered := str(result.get("text", "")).to_lower()
	return lowered.contains("don't know") or lowered.contains("do not know") \
		or lowered.contains("not in this exhibit") or lowered.contains("does not say") \
		or lowered.contains("no source")
