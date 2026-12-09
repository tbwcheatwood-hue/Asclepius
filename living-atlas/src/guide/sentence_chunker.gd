class_name SentenceChunker
extends RefCounted

## Splits streamed text into sentences, so speech can start on the first
## sentence instead of waiting for a whole answer.
##
## It is deliberately conservative: a split happens only after . ! or ? followed
## by whitespace, and never after a short list of abbreviations. A chunk under
## the minimum length is held back, so "Dr." does not become its own sentence.
## The remainder stays in the buffer until more text arrives.

const MIN_CHARS := 18

const ABBREVIATIONS := [
	"mr", "mrs", "ms", "dr", "prof", "st", "vs", "etc", "e.g", "i.e", "ca",
	"approx", "fig", "figs", "no", "vol", "pp", "ed", "eds", "al", "cf",
]


## Returns {sentences: Array[String], rest: String}.
static func split(buffer: String) -> Dictionary:
	var sentences: Array = []
	var start := 0
	var index := 0
	while index < buffer.length():
		var ch := buffer[index]
		if ch != "." and ch != "!" and ch != "?":
			index += 1
			continue
		var next := index + 1
		# Consume closing quotes or brackets after the punctuation.
		while next < buffer.length() and (buffer[next] == "\"" or buffer[next] == "'" or buffer[next] == ")"):
			next += 1
		var boundary := next >= buffer.length() or buffer[next] == " " or buffer[next] == "\n"
		if not boundary:
			index += 1
			continue
		if ch == "." and _is_abbreviation(buffer.substr(start, index - start + 1).strip_edges()):
			index += 1
			continue
		var piece := buffer.substr(start, index - start + 1).strip_edges()
		if piece.length() >= MIN_CHARS:
			sentences.append(piece)
			start = next
			index = next
			continue
		index = next
	var rest := buffer.substr(start).strip_edges() if start < buffer.length() else ""
	return {"sentences": sentences, "rest": rest}


static func _is_abbreviation(piece: String) -> bool:
	var words := piece.replace("(", " ").replace(")", " ").split(" ", false)
	if words.is_empty():
		return false
	var last: String = str(words[words.size() - 1]).to_lower().trim_suffix(".")
	if last.length() == 1 and last >= "a" and last <= "z":
		return true  # an initial, as in "J. Smith"
	return ABBREVIATIONS.has(last)


## Splits a finished answer into speakable pieces. Unlike `split`, the last
## fragment is returned too, because no more text is coming.
static func split_all(text: String) -> Array:
	var result: Array = []
	var buffer := text
	while true:
		var step := split(buffer)
		result.append_array(step["sentences"])
		var rest := str(step["rest"])
		if rest.length() == 0 or rest == buffer:
			if rest.length() > 0:
				result.append(rest)
			break
		buffer = rest
	if result.is_empty() and text.strip_edges().length() > 0:
		result.append(text.strip_edges())
	return result
