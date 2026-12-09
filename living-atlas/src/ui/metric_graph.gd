class_name MetricGraph
extends Control

## Three metrics over generations. Every metric is 0..1, so the axis is fixed
## and two runs can be compared without rescaling.

const SERIES := [
	{"key": "expressivity", "label": "expressivity", "color": AppTheme.BLUE},
	{"key": "transmission_accuracy", "label": "transmission accuracy", "color": AppTheme.ACCENT},
	{"key": "structural_regularity", "label": "structural regularity", "color": AppTheme.GREEN},
]

var series: Array = []
var baseline: Array = []
## A Monte Carlo summary: per-generation min, mean and max across seeds.
var band: Array = []
var title := "No run yet"

var _pad_left := 46.0
var _pad_bottom := 26.0
var _pad_top := 10.0
var _pad_right := 12.0


func _ready() -> void:
	custom_minimum_size = Vector2(360, 220)
	mouse_filter = Control.MOUSE_FILTER_PASS


func show_run(run_series: Array, run_baseline: Array = []) -> void:
	series = run_series
	baseline = run_baseline
	band = []
	queue_redraw()


## Shows the mean of a seed sweep, with the min and max across seeds as a band.
func show_sweep(summary: Array) -> void:
	band = summary
	series = MonteCarlo.mean_series(summary)
	baseline = []
	queue_redraw()


func clear() -> void:
	series = []
	baseline = []
	band = []
	title = "No run yet"
	queue_redraw()


func _plot_rect() -> Rect2:
	return Rect2(
		Vector2(_pad_left, _pad_top),
		Vector2(maxf(10.0, size.x - _pad_left - _pad_right), maxf(10.0, size.y - _pad_top - _pad_bottom))
	)


func _draw() -> void:
	var rect := _plot_rect()
	draw_rect(rect, Color(0.05, 0.06, 0.08, 0.85), true)
	for i in 6:
		var y := rect.position.y + rect.size.y * float(i) / 5.0
		draw_line(Vector2(rect.position.x, y), Vector2(rect.end.x, y), Color(0.22, 0.26, 0.33, 0.55), 1.0)
		draw_string(ThemeDB.fallback_font, Vector2(8.0, y + 4.0), "%.1f" % (1.0 - float(i) / 5.0), HORIZONTAL_ALIGNMENT_LEFT, -1, 11, AppTheme.MUTED)

	if series.is_empty():
		draw_string(ThemeDB.fallback_font, rect.position + Vector2(14.0, rect.size.y * 0.5),
			"No run yet. Press Run to start.", HORIZONTAL_ALIGNMENT_LEFT, -1, 13, AppTheme.MUTED)
		return

	var last_generation := maxi(1, int(series[series.size() - 1].get("generation", 1)))
	var x_label := "generation %d" % last_generation
	draw_string(ThemeDB.fallback_font, Vector2(rect.position.x, rect.end.y + 16.0), "0", HORIZONTAL_ALIGNMENT_LEFT, -1, 11, AppTheme.MUTED)
	draw_string(ThemeDB.fallback_font, Vector2(rect.end.x - 90.0, rect.end.y + 16.0), x_label, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, AppTheme.MUTED)

	if baseline.size() > 1:
		for definition in SERIES:
			var points := _points_for(baseline, str(definition["key"]), rect, last_generation)
			draw_polyline(points, Color(definition["color"] as Color, 0.28), 1.5, true)

	# Sweep band: the min and max across seeds, drawn faintly around the mean.
	if band.size() > 1:
		var lower := MonteCarlo.bound_series(band, "", false)
		var upper := MonteCarlo.bound_series(band, "", true)
		for definition in SERIES:
			var colour: Color = definition["color"]
			draw_polyline(_points_for(lower, str(definition["key"]), rect, last_generation), Color(colour, 0.22), 1.0, true)
			draw_polyline(_points_for(upper, str(definition["key"]), rect, last_generation), Color(colour, 0.22), 1.0, true)

	for definition in SERIES:
		var points := _points_for(series, str(definition["key"]), rect, last_generation)
		if points.size() > 1:
			draw_polyline(points, definition["color"], 2.4, true)
		elif points.size() == 1:
			draw_circle(points[0], 2.6, definition["color"])

	var legend_x := rect.position.x + 6.0
	var legend_y := rect.end.y - 6.0
	for definition in SERIES:
		draw_rect(Rect2(Vector2(legend_x, legend_y - 8.0), Vector2(9.0, 9.0)), definition["color"], true)
		draw_string(ThemeDB.fallback_font, Vector2(legend_x + 14.0, legend_y), str(definition["label"]),
			HORIZONTAL_ALIGNMENT_LEFT, -1, 11, AppTheme.INK)
		legend_x += 8.0 + 12.0 + ThemeDB.fallback_font.get_string_size(str(definition["label"]), HORIZONTAL_ALIGNMENT_LEFT, -1, 11).x


func _points_for(rows: Array, key: String, rect: Rect2, last_generation: int) -> PackedVector2Array:
	var points := PackedVector2Array()
	for row in rows:
		var generation := float(row.get("generation", 0))
		var value := clampf(float(row.get(key, 0.0)), 0.0, 1.0)
		var x := rect.position.x + (generation / float(maxi(1, last_generation))) * rect.size.x
		var y := rect.end.y - value * rect.size.y
		points.append(Vector2(x, y))
	return points
