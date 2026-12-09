class_name TestGuide
extends RefCounted

## Provider fixtures and the citation guard. No network here: live provider
## checks are a separate manual step (see README).


func run(t: AtlasTestContext) -> void:
	t.begin("guide")

	var allowed := ["src_gray2009"]
	var result := CitationGuard.validate("The tree is not a route [src:src_gray2009]. A invented one [src:made_up].", allowed)
	t.equal(result.get("used", []), ["src_gray2009"], "a valid citation is kept")
	t.equal(result.get("dropped", []), ["made_up"], "an invented citation is reported")
	t.falsy(result.get("clean", true), "the answer is marked as edited")
	t.lacks(str(result.get("text", "")), "made_up", "the invented citation is removed from the text")
	t.contains(str(result.get("text", "")), "[src:src_gray2009]", "the valid citation stays in the text")

	var grounded := CitationGuard.validate("Structure rose over generations [src:src_gray2009].", allowed)
	t.truthy(CitationGuard.is_grounded(grounded), "an answer with a valid source is grounded")
	var empty := CitationGuard.validate("I do not know; the exhibit does not cover that.", allowed)
	t.truthy(CitationGuard.is_grounded(empty), "an honest refusal counts as grounded")
	var unsourced := CitationGuard.validate("The Pacific was settled in 1500 BCE.", allowed)
	t.falsy(CitationGuard.is_grounded(unsourced), "a confident answer with no source is not grounded")

	var sse := StreamParser.parse_line("data: {\"choices\":[{\"delta\":{\"content\":\"Hello\"}}]}", "sse")
	t.equal(sse.get("text", ""), "Hello", "SSE content is extracted")
	t.truthy(StreamParser.parse_line("data: [DONE]", "sse").get("done", false), "[DONE] ends the stream")
	t.equal(StreamParser.parse_line(": keep-alive", "sse").get("text", ""), "", "an SSE comment is ignored")
	t.equal(StreamParser.parse_line("event: message", "sse").get("text", ""), "", "an SSE event line is ignored")
	var failure := StreamParser.parse_line("data: {\"error\":{\"message\":\"model not loaded\"}}", "sse")
	t.equal(failure.get("error", ""), "model not loaded", "a provider error is surfaced")

	var ndjson := StreamParser.parse_line("{\"message\":{\"content\":\"Kia ora\"},\"done\":false}", "ndjson")
	t.equal(ndjson.get("text", ""), "Kia ora", "NDJSON content is extracted")
	t.truthy(StreamParser.parse_line("{\"message\":{\"content\":\"\"},\"done\":true}", "ndjson").get("done", false), "the final NDJSON line ends the stream")

	var split := StreamParser.take_lines("one\ntwo\nthree")
	t.equal(split.get("lines", []), ["one", "two"], "complete lines are returned")
	t.equal(split.get("rest", ""), "three", "the incomplete tail is kept")

	var ollama := GuideProviders.parse_models("ollama", "{\"models\":[{\"name\":\"llama3.2\"},{\"name\":\"qwen2.5\"}]}")
	t.equal(ollama, ["llama3.2", "qwen2.5"], "Ollama models are listed")
	var openai := GuideProviders.parse_models("openai", "{\"data\":[{\"id\":\"gpt-b\"},{\"id\":\"gpt-a\"}]}")
	t.equal(openai, ["gpt-a", "gpt-b"], "OpenAI models are listed and sorted")

	t.equal(GuideProviders.chat_url("ollama", ""), "http://127.0.0.1:11434/api/chat", "Ollama defaults to loopback")
	t.equal(GuideProviders.chat_url("lm_studio", ""), "http://127.0.0.1:1234/v1/chat/completions", "LM Studio defaults to loopback")
	t.truthy(GuideProviders.needs_key("openai"), "OpenAI needs a key")
	t.falsy(GuideProviders.needs_key("ollama"), "Ollama needs no key")
	var with_key := GuideProviders.headers("openai", "sk-test")
	t.check(with_key.has("Authorization: Bearer sk-test"), "the key is sent as a bearer token")
	var without_key := GuideProviders.headers("openai", "")
	t.check(not String("\n".join(without_key)).contains("Authorization"), "no empty Authorization header is sent")
	var local_headers := GuideProviders.headers("lm_studio", "sk-ignored")
	t.check(not String("\n".join(local_headers)).contains("Authorization"), "a local provider never gets a cloud key")

	var db := ContentDB.new()
	db.load_all()
	var built := PromptBuilder.build(db, "ex_pacific_pulse", ["claim_object_gap"], "general", "What do the shells mean?")
	var messages: Array = built.get("messages", [])
	t.equal(messages.size(), 3, "the prompt has a system message, exhibit context and the question")
	var allowed_ids: Array = built.get("allowed_source_ids", [])
	t.check(allowed_ids.has("src_etnografiska_chart"), "the selected claim's source is allowed")
	t.check(not allowed_ids.has("src_gray2009"), "an unrelated source is not allowed")
	var prompt_text := JSON.stringify(messages)
	t.contains(prompt_text, "claim_object_gap", "the prompt names the selected claim")
	t.lacks(prompt_text, "A Bayesian analysis of basic vocabulary", "claims that are not selected are left out")
	var passages: Array = built.get("passages", [])
	t.check(passages.size() <= PromptBuilder.MAX_PASSAGES, "the number of passages is bounded")
	for passage in passages:
		t.truthy(bool(passage.get("approved", false)), "only approved passages reach the model")

	var test_prompt := JSON.stringify(PromptBuilder.connection_test())
	t.lacks(test_prompt, "Austronesian", "the connection test sends no exhibit content")
