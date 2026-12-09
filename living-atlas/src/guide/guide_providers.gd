class_name GuideProviders
extends RefCounted

## One provider table for LM Studio, Ollama and the OpenAI API.
##
## Local providers default to loopback and need no account. Cloud is opt-in and
## the key is never written to disk by this app. OpenAI API billing is separate
## from a ChatGPT subscription.

const LM_STUDIO := "lm_studio"
const OLLAMA := "ollama"
const OPENAI := "openai"

const TABLE := {
	"lm_studio": {
		"name": "LM Studio",
		"base": "http://127.0.0.1:1234",
		"chat_path": "/v1/chat/completions",
		"models_path": "/v1/models",
		"format": "sse",
		"needs_key": false,
		"key_env": "",
		"tls": false,
		"note": "Local server. Start LM Studio and turn on the local server.",
	},
	"ollama": {
		"name": "Ollama",
		"base": "http://127.0.0.1:11434",
		"chat_path": "/api/chat",
		"models_path": "/api/tags",
		"format": "ndjson",
		"needs_key": false,
		"key_env": "",
		"tls": false,
		"note": "Local server. Start it with: ollama serve",
	},
	"openai": {
		"name": "OpenAI API",
		"base": "https://api.openai.com",
		"chat_path": "/v1/chat/completions",
		"models_path": "/v1/models",
		"format": "sse",
		"needs_key": true,
		"key_env": "OPENAI_API_KEY",
		"tls": true,
		"note": "Cloud, opt-in. API billing is separate from a ChatGPT subscription.",
	},
}


static func ids() -> Array:
	return TABLE.keys()


static func describe(provider_id: String) -> Dictionary:
	return TABLE.get(provider_id, TABLE[LM_STUDIO])


static func base_url(provider_id: String) -> String:
	return str(describe(provider_id).get("base", ""))


## A pasted base that already ends in /v1 must not get a second /v1 from the
## path. Endpoints such as Ollama keep their own suffix and are left alone.
static func normalize_base(url: String) -> String:
	var base := url.strip_edges().rstrip("/")
	if base.ends_with("/v1"):
		base = base.substr(0, base.length() - 3)
	return base


## Empty when the provider may be used, otherwise a readable reason. The cloud
## key is only ever sent to the official OpenAI origin over https.
static func endpoint_error(provider_id: String, override_base := "") -> String:
	var base := override_base.strip_edges()
	if base.is_empty():
		base = base_url(provider_id)
	if provider_id != OPENAI:
		return ""
	if not base.begins_with("https://"):
		return "The OpenAI API needs an https endpoint. Use LM Studio or Ollama for a local server."
	var host := base.trim_prefix("https://").get_slice("/", 0)
	if host.contains(":"):
		host = host.get_slice(":", 0)
	if host != "api.openai.com":
		return "The OpenAI API key can only go to api.openai.com. Use LM Studio or Ollama for a local server."
	return ""


static func chat_url(provider_id: String, override_base := "") -> String:
	var base := override_base.strip_edges()
	if base.is_empty():
		base = base_url(provider_id)
	return normalize_base(base) + str(describe(provider_id).get("chat_path", "/v1/chat/completions"))


static func models_url(provider_id: String, override_base := "") -> String:
	var base := override_base.strip_edges()
	if base.is_empty():
		base = base_url(provider_id)
	return normalize_base(base) + str(describe(provider_id).get("models_path", "/v1/models"))


static func stream_format(provider_id: String) -> String:
	return str(describe(provider_id).get("format", "sse"))


static func needs_key(provider_id: String) -> bool:
	return bool(describe(provider_id).get("needs_key", false))


static func uses_tls(provider_id: String, url: String) -> bool:
	return url.begins_with("https://")


## Model ids from a /v1/models or /api/tags response.
static func parse_models(provider_id: String, payload: String) -> Array:
	var parsed: Variant = JSON.parse_string(payload)
	var result: Array = []
	if not (parsed is Dictionary):
		return result
	var data: Dictionary = parsed
	if provider_id == OLLAMA:
		for model in data.get("models", []):
			if model is Dictionary:
				var name := str((model as Dictionary).get("name", (model as Dictionary).get("model", "")))
				if not name.is_empty():
					result.append(name)
		return result
	for model in data.get("data", []):
		if model is Dictionary:
			var id := str((model as Dictionary).get("id", ""))
			if not id.is_empty():
				result.append(id)
	result.sort()
	return result


static func chat_body(provider_id: String, model: String, messages: Array, stream := true) -> Dictionary:
	if provider_id == OLLAMA:
		return {"model": model, "messages": messages, "stream": stream}
	return {"model": model, "messages": messages, "stream": stream, "temperature": 0.3}


static func headers(provider_id: String, api_key: String, stream := true) -> PackedStringArray:
	var headers := PackedStringArray(["Content-Type: application/json"])
	if stream:
		headers.append("Accept: text/event-stream" if stream_format(provider_id) == "sse" else "Accept: application/x-ndjson")
	if needs_key(provider_id) and not api_key.strip_edges().is_empty():
		headers.append("Authorization: Bearer " + api_key.strip_edges())
	return headers


## The key from the environment, when the learner has not typed one.
static func key_from_environment(provider_id: String) -> String:
	var env_name := str(describe(provider_id).get("key_env", ""))
	if env_name.is_empty():
		return ""
	return OS.get_environment(env_name).strip_edges()
