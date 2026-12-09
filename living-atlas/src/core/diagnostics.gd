class_name Diagnostics
extends RefCounted

## Renderer, adapter and frame-timing facts for the HUD, the bug report text
## and the README. Nothing here guesses: if a value is unavailable it says so.

const MAX_SAMPLES := 180

var samples_ms: Array[float] = []
var _accum := 0.0


func record_frame(delta: float) -> void:
	if delta <= 0.0:
		return
	samples_ms.append(delta * 1000.0)
	if samples_ms.size() > MAX_SAMPLES:
		samples_ms.pop_front()


func average_ms() -> float:
	if samples_ms.is_empty():
		return 0.0
	_accum = 0.0
	for value in samples_ms:
		_accum += value
	return _accum / float(samples_ms.size())


func p95_ms() -> float:
	if samples_ms.is_empty():
		return 0.0
	var sorted := samples_ms.duplicate()
	sorted.sort()
	var index := int(floor(float(sorted.size() - 1) * 0.95))
	return sorted[clampi(index, 0, sorted.size() - 1)]


func fps() -> float:
	var avg := average_ms()
	return 0.0 if avg <= 0.0 else 1000.0 / avg


static func adapter_snapshot() -> Dictionary:
	var rendering_method := str(ProjectSettings.get_setting("rendering/renderer/rendering_method", "unknown"))
	var adapter := ""
	var vendor := ""
	var api := ""
	if ClassDB.class_exists("RenderingServer"):
		adapter = str(RenderingServer.get_video_adapter_name())
		vendor = str(RenderingServer.get_video_adapter_vendor())
		api = str(RenderingServer.get_video_adapter_api_version())
	return {
		"rendering_method": rendering_method,
		"rendering_driver": str(ProjectSettings.get_setting("rendering/rendering_device/driver", "n/a")),
		"adapter": adapter if not adapter.is_empty() else "unavailable",
		"vendor": vendor if not vendor.is_empty() else "unavailable",
		"api_version": api if not api.is_empty() else "unavailable",
		"engine": str(Engine.get_version_info().get("string", "unknown")),
		"os": OS.get_name(),
		"window": "%dx%d" % [DisplayServer.window_get_size().x, DisplayServer.window_get_size().y],
		"headless": DisplayServer.get_name() == "headless",
	}


func summary(quality: Dictionary) -> String:
	var adapter := adapter_snapshot()
	var lines := PackedStringArray()
	lines.append("Living Atlas %s" % str(ProjectSettings.get_setting("application/config/version", "?")))
	lines.append("Engine: Godot %s" % adapter["engine"])
	lines.append("Renderer: %s (%s)" % [adapter["rendering_method"], adapter["rendering_driver"]])
	lines.append("GPU: %s / %s" % [adapter["adapter"], adapter["vendor"]])
	lines.append("GPU API: %s" % adapter["api_version"])
	lines.append("Window: %s" % adapter["window"])
	lines.append("Quality: %s, render scale %.2f" % [str(quality.get("name", "?")), float(quality.get("render_scale", 1.0))])
	lines.append("Frame: %.2f ms avg, %.2f ms p95, %.0f fps" % [average_ms(), p95_ms(), fps()])
	return "\n".join(lines)
