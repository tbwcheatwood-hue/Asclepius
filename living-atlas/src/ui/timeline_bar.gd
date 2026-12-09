class_name TimelineBar
extends Control

## Scrubbable BCE/CE timeline: play, pause, speed, region and topic filters.
##
## Evidence windows are drawn as bands, so a learner sees the uncertainty of a
## date instead of a single false-precision point.

signal year_changed(year: int)
signal filter_changed(region: String, topic: String)
signal play_state_changed(playing: bool)

const START_YEAR := -6000
const END_YEAR := 2026
const TRACK_HEIGHT := 34.0

var year := 1200
var playing := false
var speed := 25.0
var regions: Array = []
var topics: Array = []
var filter_region := "all"
var filter_topic := "all"
var bands: Array = []
var window_start := START_YEAR
var window_end := END_YEAR
var _dragging := false
var _accumulator := 0.0
var _font: Font

var _play_button: Button
var _speed_option: OptionButton
var _region_option: OptionButton
var _topic_option: OptionButton


func _ready() -> void:
	custom_minimum_size = Vector2(0, 96)
	mouse_filter = Control.MOUSE_FILTER_STOP
	_build_controls()


func _build_controls() -> void:
	var row := HBoxContainer.new()
	row.set_anchors_and_offsets_preset(Control.PRESET_TOP_WIDE)
	row.offset_left = 14
	row.offset_right = -14
	row.offset_top = 8
	row.add_theme_constant_override("separation", 10)
	add_child(row)

	_play_button = Button.new()
	_play_button.text = "Play"
	_play_button.tooltip_text = "Play the timeline (Space)"
	_play_button.focus_mode = Control.FOCUS_ALL
	_play_button.pressed.connect(toggle_play)
	row.add_child(_play_button)

	var speed_label := Label.new()
	speed_label.text = "Speed"
	row.add_child(speed_label)
	_speed_option = OptionButton.new()
	_speed_option.add_item("slow (10 yr/s)")
	_speed_option.add_item("normal (25 yr/s)")
	_speed_option.add_item("fast (100 yr/s)")
	_speed_option.select(1)
	_speed_option.item_selected.connect(func(index: int) -> void:
		speed = [10.0, 25.0, 100.0][index])
	row.add_child(_speed_option)

	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(spacer)

	var region_label := Label.new()
	region_label.text = "Region"
	row.add_child(region_label)
	_region_option = OptionButton.new()
	_region_option.item_selected.connect(func(_i: int) -> void: _emit_filters())
	row.add_child(_region_option)

	var topic_label := Label.new()
	topic_label.text = "Topic"
	row.add_child(topic_label)
	_topic_option = OptionButton.new()
	_topic_option.item_selected.connect(func(_i: int) -> void: _emit_filters())
	row.add_child(_topic_option)


func set_options(region_ids: Array, topic_ids: Array) -> void:
	regions = region_ids.duplicate()
	topics = topic_ids.duplicate()
	if _region_option == null:
		return
	_region_option.clear()
	_region_option.add_item("All regions")
	for id in regions:
		_region_option.add_item(_pretty(str(id)))
	_topic_option.clear()
	_topic_option.add_item("All topics")
	for id in topics:
		_topic_option.add_item(_pretty(str(id)))


func _pretty(id: String) -> String:
	return id.replace("_", " ").capitalize()


func _emit_filters() -> void:
	if _region_option == null:
		return
	filter_region = "all" if _region_option.selected <= 0 else str(regions[_region_option.selected - 1])
	filter_topic = "all" if _topic_option.selected <= 0 else str(topics[_topic_option.selected - 1])
	filter_changed.emit(filter_region, filter_topic)


func set_bands(new_bands: Array) -> void:
	bands = new_bands
	queue_redraw()


## The era window the guide or a claim asked for. It shades the track; it does
## not move the year handle by itself.
func set_window(start_year: int, end_year: int) -> void:
	window_start = clampi(mini(start_year, end_year), START_YEAR, END_YEAR)
	window_end = clampi(maxi(start_year, end_year), START_YEAR, END_YEAR)
	queue_redraw()


func set_year(new_year: int, silent := false) -> void:
	year = clampi(new_year, START_YEAR, END_YEAR)
	if year == 0:
		year = 1
	_accumulator = 0.0
	queue_redraw()
	if not silent:
		year_changed.emit(year)


func toggle_play() -> void:
	playing = not playing
	_accumulator = 0.0
	if _play_button != null:
		_play_button.text = "Pause" if playing else "Play"
	play_state_changed.emit(playing)


func _process(delta: float) -> void:
	if not playing:
		return
	# A fractional accumulator keeps the speed in years per second at any frame
	# rate. Rounding each frame would give zero at 60 fps for 25 years/s.
	_accumulator += speed * delta
	var step := int(floor(_accumulator))
	if step <= 0:
		return
	_accumulator -= float(step)
	var next := year + step
	if next >= END_YEAR:
		next = END_YEAR
		playing = false
		if _play_button != null:
			_play_button.text = "Play"
		play_state_changed.emit(false)
	year = clampi(next, START_YEAR, END_YEAR)
	if year == 0:
		year = 1
	queue_redraw()
	year_changed.emit(year)


func _gui_input(event: InputEvent) -> void:
	if event is InputEventMouseButton:
		var mb := event as InputEventMouseButton
		if mb.button_index == MOUSE_BUTTON_LEFT:
			_dragging = mb.pressed
			if mb.pressed:
				_scrub_to(mb.position.x)
			accept_event()
	elif event is InputEventMouseMotion and _dragging:
		var mm := event as InputEventMouseMotion
		_scrub_to(mm.position.x)
		accept_event()


func _scrub_to(x: float) -> void:
	var rect := _track_rect()
	var fraction := clampf((x - rect.position.x) / maxf(1.0, rect.size.x), 0.0, 1.0)
	set_year(AtlasMath.fraction_to_year(fraction, START_YEAR, END_YEAR))


func _track_rect() -> Rect2:
	var top := size.y - TRACK_HEIGHT - 14.0
	return Rect2(Vector2(14.0, top), Vector2(size.x - 28.0, TRACK_HEIGHT))


func _draw() -> void:
	var rect := _track_rect()
	draw_rect(rect, Color(0.07, 0.09, 0.13, 0.92), true)
	draw_rect(rect, Color(0.24, 0.31, 0.42, 1.0), false, 1.0)

	# Century ticks, labelled every 1000 years.
	var tick := 1000
	var y := -6000
	while y <= END_YEAR:
		if y >= START_YEAR:
			var fy := AtlasMath.year_to_fraction(y, START_YEAR, END_YEAR)
			var x := rect.position.x + fy * rect.size.x
			draw_line(Vector2(x, rect.position.y), Vector2(x, rect.end.y), Color(0.3, 0.38, 0.5, 0.55), 1.0)
			var label := AtlasMath.format_year(y) if y != 0 else "1 CE"
			draw_string(ThemeDB.fallback_font, Vector2(x + 3.0, rect.end.y + 14.0), label, HORIZONTAL_ALIGNMENT_LEFT, -1, 11, Color(0.62, 0.7, 0.82))
		y += tick

	if window_start > START_YEAR or window_end < END_YEAR:
		var w_start := AtlasMath.year_to_fraction(window_start, START_YEAR, END_YEAR)
		var w_end := AtlasMath.year_to_fraction(window_end, START_YEAR, END_YEAR)
		var window_rect := Rect2(
			Vector2(rect.position.x + w_start * rect.size.x, rect.position.y),
			Vector2(maxf(2.0, (w_end - w_start) * rect.size.x), rect.size.y)
		)
		draw_rect(window_rect, Color(0.55, 0.78, 1.0, 0.12), true)
		draw_rect(window_rect, Color(0.55, 0.78, 1.0, 0.55), false, 1.0)

	for band in bands:
		var start := int(band.get("start", 0))
		var end := int(band.get("end", 0))
		var colour: Color = band.get("color", Color(0.5, 0.7, 1.0, 0.4))
		var f_start := AtlasMath.year_to_fraction(start, START_YEAR, END_YEAR)
		var f_end := AtlasMath.year_to_fraction(end, START_YEAR, END_YEAR)
		var band_rect := Rect2(
			Vector2(rect.position.x + f_start * rect.size.x, rect.position.y + 4.0),
			Vector2(maxf(2.0, (f_end - f_start) * rect.size.x), rect.size.y - 8.0)
		)
		draw_rect(band_rect, colour, true)

	var fraction := AtlasMath.year_to_fraction(year, START_YEAR, END_YEAR)
	var handle_x := rect.position.x + fraction * rect.size.x
	draw_line(Vector2(handle_x, rect.position.y - 6.0), Vector2(handle_x, rect.end.y + 4.0), Color(1.0, 0.86, 0.5), 2.0)
	draw_circle(Vector2(handle_x, rect.position.y - 6.0), 5.0, Color(1.0, 0.86, 0.5))
	var label_x := clampf(handle_x + 8.0, rect.position.x + 2.0, rect.end.x - 90.0)
	draw_string(ThemeDB.fallback_font, Vector2(label_x, rect.position.y - 12.0),
		AtlasMath.format_year(year), HORIZONTAL_ALIGNMENT_LEFT, -1, 15, Color(1.0, 0.9, 0.7))
