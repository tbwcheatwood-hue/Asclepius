class_name PromptBuilder
extends RefCounted

## Builds the guide's input from the current exhibit only.
##
## The model sees: the exhibit summary, the claims that are on screen, and a
## small set of curator-approved passages with their source ids. It never sees
## the whole content pack, learner notes, or the filesystem.

const MAX_PASSAGES := 5
const MAX_CLAIM_CHARS := 420

const SYSTEM_RULES := """You are the guide in Living Atlas, a museum app about cultural history.

Rules you must follow:
1. Use only the exhibit claims and reference passages given below. If they do not answer the question, say so plainly and name what is missing.
2. Cite where a statement comes from with a tag like [src:SOURCE_ID]. Use only the source ids that are listed. Never invent an id, a page number, a date or a quotation.
3. Mark uncertainty in words: say "the evidence suggests" or "this is an inference" when the claim is not an observation.
4. Do not say what ancient people spoke, thought or intended beyond what the sources state.
5. Never say that a model run proves a past event. A simulation shows what a model does with its assumptions.
6. Do not rank cultures, and do not treat language, identity and ancestry as the same thing.
7. Keep answers under 180 words and write plain sentences. You may answer at the requested level: kid, general or advanced.
"""


## Returns {"messages": Array, "allowed_source_ids": Array, "passages": Array}
static func build(db: ContentDB, exhibit_id: String, claim_ids: Array, level: String, question: String) -> Dictionary:
	var exhibit := db.get_exhibit(exhibit_id)
	if exhibit.is_empty():
		return {"messages": [], "allowed_source_ids": [], "passages": []}

	var allowed := {}
	var claim_lines := PackedStringArray()
	var claims: Array = exhibit.get("claims", [])
	for claim in claims:
		var claim_id := str(claim.get("id", ""))
		if not claim_ids.is_empty() and not claim_ids.has(claim_id):
			continue
		var text := str(claim.get("text", ""))
		if text.length() > MAX_CLAIM_CHARS:
			text = text.substr(0, MAX_CLAIM_CHARS) + "…"
		var source_tags := PackedStringArray()
		for source_id in claim.get("source_ids", []):
			allowed[str(source_id)] = true
			source_tags.append("[src:%s]" % source_id)
		claim_lines.append("- (%s, %s) %s %s" % [
			claim_id, str(claim.get("confidence", "unknown")), text, " ".join(source_tags)
		])

	var passages := db.approved_passages(exhibit_id, claim_ids, MAX_PASSAGES)
	var passage_lines := PackedStringArray()
	for passage in passages:
		allowed[str(passage.get("source_id", ""))] = true
		passage_lines.append("- [src:%s] (%s) %s" % [
			str(passage.get("source_id", "")), str(passage.get("locator", "")), str(passage.get("text", ""))
		])

	var date_range: Dictionary = exhibit.get("date_range", {})
	var context_lines := PackedStringArray()
	context_lines.append("Exhibit: %s" % str(exhibit.get("title", "")))
	context_lines.append("Region as filed: %s" % str(exhibit.get("region", "")))
	context_lines.append("Date window: %s (basis: %s)" % [
		AtlasMath.format_range(int(date_range.get("start", 0)), int(date_range.get("end", 0))),
		str(date_range.get("basis", "not stated")),
	])
	context_lines.append("Summary: %s" % str(exhibit.get("summary", "")))
	context_lines.append("Boundaries: %s" % str(exhibit.get("boundary_note", "not stated")))
	context_lines.append("Explanation level requested: %s" % level)
	context_lines.append("")
	context_lines.append("Claims on screen:")
	context_lines.append("\n".join(claim_lines) if claim_lines.size() > 0 else "- (none selected)")
	context_lines.append("")
	context_lines.append("Approved reference passages:")
	context_lines.append("\n".join(passage_lines) if passage_lines.size() > 0 else "- (none available)")

	var messages: Array = [
		{"role": "system", "content": SYSTEM_RULES},
		{"role": "user", "content": "\n".join(context_lines)},
		{"role": "user", "content": question},
	]
	return {"messages": messages, "allowed_source_ids": allowed.keys(), "passages": passages}


## A separate, tiny prompt for the connection test. It does not include exhibit
## content, so a failed test cannot leak content to a new endpoint.
static func connection_test() -> Array:
	return [
		{"role": "system", "content": "Reply with the single word: ready"},
		{"role": "user", "content": "Connection test from Living Atlas."},
	]
