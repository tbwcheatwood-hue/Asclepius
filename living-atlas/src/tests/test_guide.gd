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

	# --- endpoint policy and the connection test verdict ------------------
	t.equal(GuideProviders.endpoint_error("openai", ""), "", "the official OpenAI endpoint is accepted")
	t.contains(GuideProviders.endpoint_error("openai", "http://api.openai.com"), "https", "an OpenAI key needs https")
	t.contains(GuideProviders.endpoint_error("openai", "https://example.test"), "api.openai.com", "an OpenAI key stays on its origin")
	t.equal(GuideProviders.endpoint_error("lm_studio", "http://127.0.0.1:1234"), "", "a local endpoint is accepted")
	t.equal(GuideProviders.normalize_base("http://127.0.0.1:1234/v1"), "http://127.0.0.1:1234", "a pasted /v1 base is normalised")
	t.equal(GuideProviders.chat_url("lm_studio", "http://127.0.0.1:1234/v1"), "http://127.0.0.1:1234/v1/chat/completions", "a /v1 base does not double the chat path")
	t.equal(GuideProviders.models_url("lm_studio", "http://127.0.0.1:1234/v1/"), "http://127.0.0.1:1234/v1/models", "a /v1 base does not double the model path")

	var answered := GuideController.connection_test_message({"text": "ready"})
	t.truthy(bool(answered.get("ok", false)), "a non-empty answer passes the connection test")
	var silent := GuideController.connection_test_message({"text": "   "})
	t.falsy(bool(silent.get("ok", true)), "an empty answer fails the connection test")
	t.contains(str(silent.get("message", "")), "no text", "the failed test says what was wrong")

	var escape_panel := GuidePanel.new()
	escape_panel._build()
	t.equal(escape_panel._escape("[b]x[/b]"), "[lb]b]x[lb]/b]", "brackets are escaped before BBCode")
	escape_panel.set_streaming(true)
	escape_panel.show_error("connection refused")
	t.falsy(escape_panel._ask_button.disabled, "a failed answer re-enables Ask")
	escape_panel.set_streaming(true)
	escape_panel.show_offline_results("a question", [])
	t.falsy(escape_panel._ask_button.disabled, "offline results re-enable Ask")
	escape_panel.show_answer({"text": "A claim [source:pacific_languages].", "clean": true, "used": ["pacific_languages"]},
		[{"id": "pacific_languages", "title": "Gray et al. 2009"}], true)
	t.contains(escape_panel._transcript.text, "does not prove the claim", "a cited answer says a citation is not proof")
	t.contains(escape_panel._transcript.text, "[lb]source:pacific_languages]", "answer text is escaped")
	escape_panel.free()

	# --- offline retriever ---------------------------------------------------
	var retriever_db := ContentDB.new()
	var retriever_report := retriever_db.load_all()
	t.truthy(bool(retriever_report.get("ok", false)), "the packs load for the retriever test")
	var retriever := LocalRetriever.new()
	retriever.build(retriever_db)
	t.check(retriever.size() > 20, "the index holds records from the active packs")
	var hits := retriever.search("stick chart navigation", 4)
	t.check(not hits.is_empty(), "a question about a stick chart finds records")
	t.check(hits.size() <= 4, "the retriever returns at most the asked number of records")
	t.contains(JSON.stringify(hits), "stick", "the top records mention the searched words")
	var quiet := retriever.search("   ", 3)
	t.equal(quiet.size(), 0, "an empty question returns nothing")
	var nonsense := retriever.search("zzzzqqq", 3)
	t.equal(nonsense.size(), 0, "a word in no record returns nothing")
	t.check(LocalRetriever.tokenize("The Stick-Chart, 1884!").has("stick"), "tokenising keeps words and drops stopwords")
	t.check(not LocalRetriever.tokenize("the of and").has("the"), "stopwords are dropped")
	t.check(LocalRetriever.snippet("a long text about stick charts and shells", ["stick"]).contains("stick"),
		"a snippet is taken around the match")

	# --- tool protocol -------------------------------------------------------
	var place_id := str(db.place_ids()[0])
	var parsed := ToolProtocol.parse("Here you go.\n```json\n{\"tool\": \"fly_to\", \"args\": {\"site_id\": \"%s\"}}\n```\n" % place_id)
	t.equal((parsed.get("calls", []) as Array).size(), 1, "a fenced tool call is parsed")
	t.contains(str(parsed.get("text", "")), "Here you go", "the prose around the block is kept")
	t.lacks(str(parsed.get("text", "")), "fly_to", "the tool block is removed from the text")
	var checked := ToolProtocol.validate((parsed.get("calls", []) as Array)[0], db)
	t.truthy(bool(checked.get("ok", false)), "a call to a real place is accepted")
	t.equal(str((checked.get("action", {}) as Dictionary).get("route", "")), "globe", "the accepted call routes to the globe")
	var refused := ToolProtocol.validate({"tool": "fly_to", "args": {"site_id": "place_nowhere"}}, db)
	t.falsy(bool(refused.get("ok", true)), "a call to an invented place is refused")
	t.contains(str(refused.get("reason", "")), "place_nowhere", "the refusal names the bad id")
	t.falsy(bool(ToolProtocol.validate({"tool": "delete_everything", "args": {}}, db).get("ok", true)),
		"an unknown tool is refused")
	t.falsy(bool(ToolProtocol.validate({"tool": "set_year", "args": {"year": 0}}, db).get("ok", true)),
		"year zero is refused")
	t.falsy(bool(ToolProtocol.validate({"tool": "set_era_window", "args": {"start_year": 1500, "end_year": 1400}}, db).get("ok", true)),
		"a window that ends before it starts is refused")
	t.truthy(bool(ToolProtocol.validate({"tool": "set_year", "args": {"year": 1200}}, db).get("ok", false)),
		"a valid year is accepted")
	var native := ToolProtocol.parse("```json\n{\"function\": {\"name\": \"toggle_map_mode\", \"arguments\": \"{\\\"mode\\\": \\\"map\\\"}\"}}\n```")
	t.equal((native.get("calls", []) as Array).size(), 1, "an OpenAI-style tool call is parsed")
	t.equal(str(((native.get("calls", []) as Array)[0] as Dictionary).get("source", "")), "native",
		"the native form is marked as such")
	var too_many := ""
	for index in ToolProtocol.MAX_CALLS + 2:
		too_many += "```json\n{\"tool\": \"set_year\", \"args\": {\"year\": %d}}\n```\n" % (100 + index)
	var capped := ToolProtocol.parse(too_many)
	t.equal((capped.get("calls", []) as Array).size(), ToolProtocol.MAX_CALLS, "extra tool calls are not accepted")
	t.check(not (capped.get("errors", []) as Array).is_empty(), "the extra calls are reported")
	var prose := ToolProtocol.parse("No tools here, just words.")
	t.equal((prose.get("calls", []) as Array).size(), 0, "prose has no tool calls")
	t.contains(ToolProtocol.prompt_text(), "fly_to", "the prompt text lists the tools")

	# --- sentence streaming --------------------------------------------------
	var stream := SentenceChunker.split("The first sentence is long enough to speak. The second one is here too! ")
	t.equal((stream.get("sentences", []) as Array).size(), 2, "complete sentences are split out")
	t.equal(str(stream.get("rest", "")), "", "nothing is left when the text ends on a sentence")
	var partial := SentenceChunker.split("This sentence is not finished yet")
	t.equal((partial.get("sentences", []) as Array).size(), 0, "an unfinished sentence is held back")
	t.contains(str(partial.get("rest", "")), "not finished", "the unfinished text stays in the buffer")
	var abbreviation := SentenceChunker.split("Dr. Smith measured the chart. It was a long study.")
	t.equal((abbreviation.get("sentences", []) as Array).size(), 2, "an abbreviation does not end a sentence")
	t.contains(str((abbreviation.get("sentences", []) as Array)[0]), "Dr. Smith", "the abbreviation stays in its sentence")
	var short_answer := SentenceChunker.split_all("One short. Two.")
	t.equal(short_answer.size(), 1, "a very short answer is spoken as one piece, not dropped")
	t.contains(str(short_answer[0]), "Two", "split_all keeps the last fragment")

	# --- the loaded tour belongs to the exhibit, not only to a tour id -------
	var guide_probe := GuideController.new()
	guide_probe.state = AppState.new()
	guide_probe.tour = TourRunner.new()
	guide_probe.state.exhibit_id = "ex_one"
	guide_probe.tour.load_tour({"id": "", "steps": [{"id": "a", "route": "globe", "caption": "A"}]})
	t.truthy(guide_probe.needs_tour_reload({"id": "", "steps": [{"id": "b", "route": "globe", "caption": "B"}]}),
		"an id-less tour is reloaded when the exhibit changes")
	guide_probe._loaded_tour_exhibit_id = "ex_one"
	t.falsy(guide_probe.needs_tour_reload({"id": "", "steps": [{"id": "a", "route": "globe", "caption": "A"}]}),
		"the same exhibit keeps its loaded tour")
	guide_probe.state.exhibit_id = "ex_two"
	t.truthy(guide_probe.needs_tour_reload({"id": "", "steps": [{"id": "a", "route": "globe", "caption": "A"}]}),
		"a second exhibit does not inherit the first exhibit's tour")
	guide_probe.tour.load_tour({"id": "tour_a", "steps": [{"id": "a", "route": "globe", "caption": "A"}]})
	t.truthy(guide_probe.needs_tour_reload({"id": "tour_b", "steps": []}), "a different tour id reloads")
	# The probe never entered the tree, so its speech node has no owner.
	guide_probe.speech.free()
	guide_probe.free()
