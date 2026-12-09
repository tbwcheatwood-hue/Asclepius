class_name Persistence
extends RefCounted

## Local state and settings, written to user:// as JSON.
##
## Secrets are never written here. The OpenAI key lives in memory for the
## session, or comes from the OPENAI_API_KEY environment variable.

const SCHEMA_VERSION := 1
const STATE_FILE := "user://state.json"
const SETTINGS_FILE := "user://settings.json"

## Test hook: point both files at a temporary directory.
static var directory_override := ""


static func _resolve(file_name: String) -> String:
	if directory_override.is_empty():
		return file_name
	return directory_override.path_join(file_name.get_file())


static func save_state(state: Dictionary) -> Error:
	var payload := {
		"schema": SCHEMA_VERSION,
		"saved_utc": Time.get_datetime_string_from_system(true),
		"state": state,
	}
	return _write_json(_resolve(STATE_FILE), payload)


static func load_state() -> Dictionary:
	var payload := _read_json(_resolve(STATE_FILE))
	if payload.is_empty() or int(payload.get("schema", 0)) != SCHEMA_VERSION:
		return {}
	var state = payload.get("state", {})
	return state if state is Dictionary else {}


static func save_settings(settings: Dictionary) -> Error:
	var safe := {}
	for key in settings.keys():
		var key_name := str(key)
		if key_name.contains("key") or key_name.contains("secret") or key_name.contains("token"):
			continue
		safe[key_name] = settings[key]
	var payload := {"schema": SCHEMA_VERSION, "settings": safe}
	return _write_json(_resolve(SETTINGS_FILE), payload)


static func load_settings() -> Dictionary:
	var payload := _read_json(_resolve(SETTINGS_FILE))
	if payload.is_empty() or int(payload.get("schema", 0)) != SCHEMA_VERSION:
		return {}
	var settings = payload.get("settings", {})
	return settings if settings is Dictionary else {}


## Write to a temporary file, then rename, so a crash cannot leave half a file.
static func _write_json(path: String, payload: Dictionary) -> Error:
	var dir_path := path.get_base_dir()
	if not DirAccess.dir_exists_absolute(dir_path):
		var make_error := DirAccess.make_dir_recursive_absolute(dir_path)
		if make_error != OK and make_error != ERR_ALREADY_EXISTS:
			return make_error
	var tmp_path := path + ".tmp"
	var file := FileAccess.open(tmp_path, FileAccess.WRITE)
	if file == null:
		return FileAccess.get_open_error()
	file.store_string(JSON.stringify(payload, "  ", false) + "\n")
	file.flush()
	file.close()
	var rename_error := DirAccess.rename_absolute(tmp_path, path)
	if rename_error != OK:
		# Some filesystems cannot rename over an existing file.
		DirAccess.remove_absolute(path)
		rename_error = DirAccess.rename_absolute(tmp_path, path)
	return rename_error


static func _read_json(path: String) -> Dictionary:
	if not FileAccess.file_exists(path):
		return {}
	var text := FileAccess.get_file_as_string(path)
	if text.is_empty():
		return {}
	var parsed: Variant = JSON.parse_string(text)
	return parsed if parsed is Dictionary else {}
