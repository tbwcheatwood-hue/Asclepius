class_name ScaleBar
extends Control

## A metric and imperial reference bar under the inspection camera.
##
## The length is computed from the camera distance and field of view by
## MuseumView, so the bar is a scale for the current view, not a fixed sticker.

var centimetres := 10.0
var active := true


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_RIGHT)
	custom_minimum_size = Vector2(260, 54)
	offset_left = -300
	offset_right = -40
	offset_top = -210
	offset_bottom = -156


func set_measure(cm: float, enabled: bool) -> void:
	centimetres = maxf(0.1, cm)
	active = enabled
	visible = enabled
	queue_redraw()


func _draw() -> void:
	if not active:
		return
	var mid_y := size.y * 0.55
	draw_line(Vector2(10.0, mid_y), Vector2(size.x - 10.0, mid_y), Color(1.0, 0.88, 0.6, 0.9), 2.0)
	draw_line(Vector2(10.0, mid_y - 6.0), Vector2(10.0, mid_y + 6.0), Color(1.0, 0.88, 0.6, 0.9), 2.0)
	draw_line(Vector2(size.x - 10.0, mid_y - 6.0), Vector2(size.x - 10.0, mid_y + 6.0), Color(1.0, 0.88, 0.6, 0.9), 2.0)
	var inches := centimetres / 2.54
	var label := "%s cm · %s in" % [_trim(centimetres), _trim(inches)]
	draw_string(ThemeDB.fallback_font, Vector2(10.0, mid_y - 12.0), label, HORIZONTAL_ALIGNMENT_LEFT, -1, 12,
		Color(0.95, 0.92, 0.82))
	draw_string(ThemeDB.fallback_font, Vector2(10.0, size.y - 4.0),
		"Reference at the current camera distance. It scales with zoom.", HORIZONTAL_ALIGNMENT_LEFT, -1, 10,
		Color(0.62, 0.68, 0.76))


func _trim(value: float) -> String:
	return str(int(round(value))) if value >= 1.0 else "%.1f" % value
