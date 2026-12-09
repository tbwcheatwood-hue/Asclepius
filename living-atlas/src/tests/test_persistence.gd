class_name TestPersistence
extends RefCounted

## Saved state is local, versioned, atomic enough for this app, and holds no key.
## The test writes under the system temp directory, never the user data directory.


func run(t: AtlasTestContext) -> void:
	t.begin("persistence")

	var directory := OS.get_temp_dir().path_join("living-atlas-test-%d" % Time.get_ticks_usec())
	DirAccess.make_dir_recursive_absolute(directory)
	Persistence.directory_override = directory
	t.truthy(directory.begins_with(OS.get_temp_dir()), "the test directory is under the system temp directory")
	t.falsy(directory.begins_with(OS.get_user_data_dir()), "the test directory is not the user data directory")

	var state := {"context": {"exhibit_id": "ex_pacific_pulse", "timeline_year": 1884}, "route": "museum"}
	t.equal(Persistence.save_state(state), OK, "state writes")
	t.truthy(FileAccess.file_exists(directory.path_join("state.json")), "the state file is written under the temp directory")
	var restored := Persistence.load_state()
	t.equal(restored.get("route", ""), "museum", "the route is restored")
	t.equal(restored.get("context", {}).get("timeline_year", 0), 1884, "the year is restored")

	Persistence.save_settings({"provider_id": "openai", "model": "gpt-4o-mini", "api_key": "sk-should-not-be-written", "secret_note": "no"})
	var settings := Persistence.load_settings()
	t.equal(settings.get("provider_id", ""), "openai", "non-secret settings are saved")
	t.falsy(settings.has("api_key"), "an api_key is never written")
	t.falsy(settings.has("secret_note"), "a field named like a secret is dropped")

	var file := FileAccess.open(directory.path_join("state.json"), FileAccess.WRITE)
	file.store_string("{not json")
	file.close()
	t.equal(Persistence.load_state(), {}, "a corrupt state file is ignored, not fatal")
	Persistence.directory_override = ""
	DirAccess.remove_absolute(directory.path_join("state.json"))
	DirAccess.remove_absolute(directory.path_join("settings.json"))
	DirAccess.remove_absolute(directory)
