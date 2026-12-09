class_name QualityProfile
extends RefCounted

## Render quality presets. Each preset states what it turns off, so the UI can
## show the same facts a README claims.

enum Preset { CINEMATIC, BALANCED, PERFORMANCE, COMPATIBILITY }

const NAMES := ["Cinematic", "Balanced", "Performance", "Compatibility"]
const PRESET_IDS := ["cinematic", "balanced", "performance", "compatibility"]


static func from_id(id: String) -> int:
	var index := PRESET_IDS.find(id)
	return index if index >= 0 else Preset.CINEMATIC


static func id_of(preset: int) -> String:
	return PRESET_IDS[clampi(preset, 0, PRESET_IDS.size() - 1)]


static func name_of(preset: int) -> String:
	return NAMES[clampi(preset, 0, NAMES.size() - 1)]


static func needs_compatibility_renderer(preset: int) -> bool:
	return preset == Preset.COMPATIBILITY


## Applies a preset and returns a description for the UI and the diagnostics
## panel. `globe` is any node with a `configure_detail(rings, segments)` method,
## or null when no globe is present.
static func apply(preset: int, viewport: Viewport, globe: Node = null) -> Dictionary:
	if viewport == null:
		return {}
	var description := {
		"preset": id_of(preset),
		"name": name_of(preset),
		"render_scale": 1.0,
		"msaa": "off",
		"taa": false,
		"disables": [],
		"globe_detail": "default",
	}
	match preset:
		Preset.CINEMATIC:
			viewport.scaling_3d_scale = 1.0
			viewport.msaa_3d = Viewport.MSAA_4X
			viewport.screen_space_aa = Viewport.SCREEN_SPACE_AA_FXAA
			viewport.use_taa = true
			viewport.use_debanding = true
			description["msaa"] = "4x"
			description["taa"] = true
			description["disables"] = []
			description["globe_detail"] = "256x128"
			_configure_globe(globe, 256, 128)
		Preset.BALANCED:
			viewport.scaling_3d_scale = 0.9
			viewport.msaa_3d = Viewport.MSAA_2X
			viewport.screen_space_aa = Viewport.SCREEN_SPACE_AA_FXAA
			viewport.use_taa = false
			viewport.use_debanding = true
			description["render_scale"] = 0.9
			description["msaa"] = "2x"
			description["disables"] = ["temporal anti-aliasing"]
			description["globe_detail"] = "192x96"
			_configure_globe(globe, 192, 96)
		Preset.PERFORMANCE:
			viewport.scaling_3d_scale = 0.75
			viewport.msaa_3d = Viewport.MSAA_DISABLED
			viewport.screen_space_aa = Viewport.SCREEN_SPACE_AA_FXAA
			viewport.use_taa = false
			viewport.use_debanding = false
			description["render_scale"] = 0.75
			description["disables"] = ["temporal anti-aliasing", "multi-sample anti-aliasing", "debanding", "star count halved"]
			description["globe_detail"] = "128x64"
			_configure_globe(globe, 128, 64)
		Preset.COMPATIBILITY:
			viewport.scaling_3d_scale = 0.75
			viewport.msaa_3d = Viewport.MSAA_DISABLED
			viewport.screen_space_aa = Viewport.SCREEN_SPACE_AA_FXAA
			viewport.use_taa = false
			viewport.use_debanding = false
			description["render_scale"] = 0.75
			description["disables"] = [
				"Forward+ features: SDFGI, volumetric fog and clustered lights (renderer is Compatibility)",
				"temporal anti-aliasing",
				"multi-sample anti-aliasing",
				"atmosphere pass",
				"globe mesh detail",
			]
			description["globe_detail"] = "96x48"
			_configure_globe(globe, 96, 48)
	return description


static func _configure_globe(globe: Node, rings: int, segments: int) -> void:
	if globe != null and globe.has_method("configure_detail"):
		globe.call("configure_detail", rings, segments)
