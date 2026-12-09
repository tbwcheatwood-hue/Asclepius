class_name LocalRetriever
extends RefCounted

## A small BM25 index over every loaded pack, with no dependency and no model.
##
## It is the offline half of the guide: when nothing else can answer, the
## retriever still finds the passages that mention what the learner asked about,
## and the prompt builder can ground an answer on those. It never writes text and
## never decides what is true; it only ranks what is already in the packs.

const K1 := 1.4
const B := 0.75
const SNIPPET_CHARS := 240

const STOPWORDS := [
	"the", "a", "an", "and", "or", "of", "in", "on", "to", "is", "are", "was",
	"were", "for", "with", "that", "this", "it", "as", "at", "by", "from", "be",
	"what", "how", "why", "did", "do", "does", "about", "which", "who", "when",
]

var docs: Array = []
var _df := {}
var _avg_len := 1.0


## Builds the index from the active packs. Only records that a learner can see
## in the app are indexed, so the retriever cannot surface hidden content.
func build(content: ContentDB) -> void:
	docs.clear()
	_df.clear()
	if content == null:
		return
	for exhibit_id in content.exhibit_ids():
		var exhibit := content.get_exhibit(str(exhibit_id))
		var pack_id := str(exhibit.get("pack_id", ""))
		var body := PackedStringArray()
		body.append(str(exhibit.get("title", "")))
		body.append(str(exhibit.get("summary", "")))
		body.append(str(exhibit.get("boundary_note", "")))
		for claim in exhibit.get("claims", []):
			body.append(str((claim as Dictionary).get("text", "")))
			_add_doc("claim", str((claim as Dictionary).get("id", "")), str((claim as Dictionary).get("text", "")), pack_id, str(exhibit_id))
		_add_doc("exhibit", str(exhibit_id), " ".join(body), pack_id, "")
		for media in exhibit.get("media", []):
			var media_text := "%s %s %s" % [str((media as Dictionary).get("title", "")),
				str((media as Dictionary).get("credit", "")), str((media as Dictionary).get("catalog_id", ""))]
			for hotspot in (media as Dictionary).get("hotspots", []):
				media_text += " " + str((hotspot as Dictionary).get("title", "")) + " " + str((hotspot as Dictionary).get("text", ""))
			_add_doc("media", str((media as Dictionary).get("id", "")), media_text, pack_id, str(exhibit_id))
		for passage in exhibit.get("passages", []):
			_add_doc("passage", str((passage as Dictionary).get("id", "")), str((passage as Dictionary).get("text", "")), pack_id, str(exhibit_id))
		for preset in exhibit.get("lab_presets", []):
			_add_doc("preset", str((preset as Dictionary).get("id", "")), "%s %s" % [
				str((preset as Dictionary).get("label", "")), str((preset as Dictionary).get("note", ""))], pack_id, str(exhibit_id))
		for route in exhibit.get("routes", []):
			var route_text := "%s %s %s" % [str((route as Dictionary).get("label", "")),
				str((route as Dictionary).get("summary", "")), " ".join((route as Dictionary).get("goods", []))]
			_add_doc("route", str((route as Dictionary).get("id", "")), route_text, pack_id, str(exhibit_id))
	for place_id in content.place_ids():
		var place := content.get_place(str(place_id))
		_add_doc("place", str(place_id), "%s %s" % [str(place.get("label", "")), str(place.get("note", ""))],
			str(place.get("pack_id", "")), "")
	for study_id in content.studies.keys():
		var study: Dictionary = content.studies[study_id]
		_add_doc("study", str(study_id), "%s %s %s" % [str(study.get("asked", "")),
			str(study.get("measured", "")), str(study.get("concluded", ""))], "", "")
	_finalize()


func _add_doc(kind: String, id: String, text: String, pack_id: String, parent: String) -> void:
	var tokens := tokenize(text)
	if tokens.is_empty():
		return
	docs.append({"kind": kind, "id": id, "pack_id": pack_id, "parent": parent, "text": text, "tokens": tokens})


func _finalize() -> void:
	_df.clear()
	var total_length := 0
	for doc in docs:
		var seen := {}
		for token in doc["tokens"]:
			if not seen.has(token):
				seen[token] = true
				_df[token] = int(_df.get(token, 0)) + 1
		total_length += (doc["tokens"] as Array).size()
	_avg_len = float(total_length) / float(maxi(1, docs.size()))


static func tokenize(text: String) -> Array:
	var tokens: Array = []
	var current := ""
	for index in text.length():
		var ch := text[index].to_lower()
		if (ch >= "a" and ch <= "z") or (ch >= "0" and ch <= "9"):
			current += ch
		elif ch == "[" or ch == "]":
			continue
		else:
			if current.length() > 1 and not STOPWORDS.has(current):
				tokens.append(current)
			current = ""
	if current.length() > 1 and not STOPWORDS.has(current):
		tokens.append(current)
	return tokens


func size() -> int:
	return docs.size()


## Returns the best matching records: [{kind, id, pack_id, parent, score, snippet}].
func search(query: String, limit := 5) -> Array:
	var query_tokens := tokenize(query)
	if query_tokens.is_empty() or docs.is_empty():
		return []
	var total_docs := float(docs.size())
	var scores: Array = []
	for doc in docs:
		var tokens: Array = doc["tokens"]
		var length := float(tokens.size())
		var counts := {}
		for token in tokens:
			counts[token] = int(counts.get(token, 0)) + 1
		var score := 0.0
		for token in query_tokens:
			if not counts.has(token):
				continue
			var df := float(_df.get(token, 0))
			var idf := log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
			var tf := float(counts[token])
			score += idf * (tf * (K1 + 1.0)) / (tf + K1 * (1.0 - B + B * length / maxf(0.001, _avg_len)))
		if score > 0.0:
			scores.append({"doc": doc, "score": score})
	scores.sort_custom(func(a: Dictionary, b: Dictionary) -> bool:
		if absf(float(a["score"]) - float(b["score"])) < 0.000001:
			return str((a["doc"] as Dictionary)["id"]) < str((b["doc"] as Dictionary)["id"])
		return float(a["score"]) > float(b["score"]))
	var results: Array = []
	for entry in scores:
		if results.size() >= limit:
			break
		var doc: Dictionary = entry["doc"]
		results.append({
			"kind": str(doc["kind"]),
			"id": str(doc["id"]),
			"pack_id": str(doc["pack_id"]),
			"parent": str(doc["parent"]),
			"score": float(entry["score"]),
			"snippet": snippet(str(doc["text"]), query_tokens),
		})
	return results


## A short excerpt around the first matching token, so a citation chip can show
## why the record was chosen.
static func snippet(text: String, tokens: Array) -> String:
	var lowered := text.to_lower()
	for token in tokens:
		var index := lowered.find(str(token))
		if index >= 0:
			var start := maxi(0, index - 60)
			var end := mini(text.length(), start + SNIPPET_CHARS)
			var piece := text.substr(start, end - start).strip_edges()
			return ("…" if start > 0 else "") + piece + ("…" if end < text.length() else "")
	return text.substr(0, mini(text.length(), SNIPPET_CHARS)).strip_edges()
