extends Node

## Living Atlas: the hub.
##
## Owns the world (globe + gallery), the routes, the one exhibit context, the
## lab runner, the guide and the scripted tour. Views do not talk to each other;
## they talk to this node, which talks to the router and the context.

const ROUTE_BOOT := "boot"
const ROUTE_GLOBE := "globe"
const ROUTE_MUSEUM := "museum"
const ROUTE_LAB := "lab"
const APP_VERSION := "0.1.0"

var db := ContentDB.new()
var router := SceneRouter.new()
var globe := GlobeView.new()
var museum := MuseumView.new()
var runner := LabRunner.new()
var guide := GuideService.new()
var tour := TourRunner.new()
var diag := Diagnostics.new()

var settings := {}
var quality: Dictionary = {}
var quality_preset := QualityProfile.Preset.CINEMATIC
var reduced_motion := false

var _ui: CanvasLayer
var _top_bar: PanelContainer
var _route_buttons := {}
var _quality_select: OptionButton
var _guide_button: Button
var _diag_button: Button
var _boot: Control
var _boot_report: RichTextLabel
var _boot_enter: Button
var _globe_hud: Control
var _search: LineEdit
var _result_list: ItemList
var _search_entries: Array = []
var _selected_label: Label
var _selected_body: Label
var _claim_list: ItemList
var _claims_card: PanelContainer
var _claim_detail: RichTextLabel
var _status_label: Label
var _timeline: TimelineBar
var _timeline_holder: PanelContainer
var _museum_panel: MuseumPanel
var _lab_panel: LabPanel
var _guide_panel: GuidePanel
var _diag_label: Label
var _reduced_check: CheckButton

var _testing_connection := false
var _allowed_sources: Array = []
var _pending_question := ""
var _tour_speaking := false

var _shot_path := ""
var _shot_view := ""
var _shot_step := -1
var _shot_frames := 0
var _state_loaded := false
var _last_save_ms := 0
var _bands: Array = []


func _ready() -> void:
	settings = Persistence.load_settings()
	_load_content()
	_build_world()
	_build_ui()
	_wire()
	_apply_settings()
	_read_shot_args()

	if _shot_path.is_empty():
		_show_boot()
	elif _shot_view == "boot":
		_show_boot()
	else:
		_boot.visible = false
		_prepare_shot_state()


# --- boot -------------------------------------------------------------------

func _load_content() -> void:
	var report := db.load_all()
	if not bool(report.get("ok", false)):
		push_warning("content validation failed")


func _show_boot() -> void:
	router.current_route = ROUTE_BOOT
	_boot.visible = true
	var lines := PackedStringArray()
	lines.append("[b]Content packs[/b]")
	if db.packs.is_empty():
		lines.append("[color=#f0786b]No packs loaded.[/color]")
	for pack in db.packs:
		lines.append("%s v%s - %s" % [str(pack.get("pack_id", "?")), str(pack.get("pack_version", "?")), str(pack.get("title", ""))])
	var errors: Array = db.report.get("errors", [])
	var warnings: Array = db.report.get("warnings", [])
	lines.append("")
	if errors.is_empty():
		lines.append("[color=#78d9a6]Validator: pass. %d warning(s).[/color]" % warnings.size())
	else:
		lines.append("[color=#f0786b]Validator: %d error(s). The atlas will not open.[/color]" % errors.size())
		for error in errors:
			lines.append("  - " + str(error))
	for warning in warnings:
		lines.append("[color=#f9c759]  ! %s[/color]" % str(warning))

	lines.append("")
	lines.append("[b]Renderer and hardware[/b]")
	var adapter := Diagnostics.adapter_snapshot()
	lines.append("Engine: Godot %s" % str(adapter["engine"]))
	lines.append("Renderer: %s" % str(adapter["rendering_method"]))
	lines.append("GPU: %s / %s" % [str(adapter["adapter"]), str(adapter["vendor"])])
	lines.append("GPU API: %s" % str(adapter["api_version"]))
	lines.append("Window: %s" % str(adapter["window"]))
	if str(adapter["adapter"]).to_lower().contains("llvmpipe") or str(adapter["adapter"]).to_lower().contains("software"):
		lines.append("[color=#f9c759]Software rasterizer detected. This is a smoke test, not evidence of hardware acceleration.[/color]")
	lines.append("")
	lines.append("[b]Controls[/b]")
	lines.append("Drag to orbit. Wheel to zoom. Arrow keys to move. R to reset. Tab moves between controls.")
	lines.append("1 2 3 in the gallery select a hotspot. G opens the guide. F3 shows frame timing.")

	_boot_report.text = "\n".join(lines)
	_boot_enter.disabled = not errors.is_empty()
	if _boot_enter.disabled:
		_boot_enter.text = "Content needs fixing"
	else:
		_boot_enter.text = "Enter the atlas"


# --- world ------------------------------------------------------------------

func _build_world() -> void:
	var world := Node3D.new()
	world.name = "World"
	add_child(world)

	var environment := Environment.new()
	environment.background_mode = Environment.BG_COLOR
	environment.background_color = Color(0.016, 0.020, 0.031)
	environment.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	environment.ambient_light_color = Color(0.55, 0.62, 0.75)
	environment.ambient_light_energy = 0.22
	environment.tonemap_mode = Environment.TONE_MAPPER_ACES
	environment.tonemap_exposure = 1.05
	environment.glow_enabled = true
	environment.glow_intensity = 0.55
	environment.glow_bloom = 0.12
	environment.glow_hdr_threshold = 1.0
	environment.adjustment_enabled = true
	environment.adjustment_contrast = 1.04
	environment.adjustment_saturation = 1.02
	var world_environment := WorldEnvironment.new()
	world_environment.environment = environment
	world.add_child(world_environment)

	world.add_child(globe)
	world.add_child(museum)

	var exhibit_points: Array = []
	for exhibit_id in db.exhibit_ids():
		exhibit_points.append(db.get_exhibit(str(exhibit_id)))
	for place_id in db.places.keys():
		var place: Dictionary = db.places[place_id]
		exhibit_points.append({
			"id": str(place_id),
			"title": str(place.get("label", place_id)),
			"location": {"lat": place.get("lat", 0.0), "lon": place.get("lon", 0.0)},
		})
	globe.set_exhibits(exhibit_points)

	var exhibit := db.get_exhibit("ex_pacific_pulse")
	globe.set_evidence(exhibit.get("evidence", []))
	_bands = _build_bands(exhibit)


func _build_bands(exhibit: Dictionary) -> Array:
	var bands: Array = []
	for claim in exhibit.get("claims", []):
		var range_data: Dictionary = claim.get("date_range", {})
		if not range_data.has("start"):
			continue
		bands.append({
			"start": int(range_data.get("start", 0)),
			"end": int(range_data.get("end", 0)),
			"color": Color(AppTheme.type_color(str(claim.get("claim_type", ""))), 0.34),
		})
	return bands


# --- UI ---------------------------------------------------------------------

func _build_ui() -> void:
	_ui = CanvasLayer.new()
	_ui.name = "UI"
	add_child(_ui)

	var theme := AppTheme.build()
	var root := Control.new()
	root.name = "Root"
	root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	root.mouse_filter = Control.MOUSE_FILTER_IGNORE
	root.theme = theme
	_ui.add_child(root)

	_build_top_bar(root)
	_build_globe_hud(root)
	_build_timeline(root)

	_museum_panel = MuseumPanel.new()
	_museum_panel.visible = false
	root.add_child(_museum_panel)

	_lab_panel = LabPanel.new()
	_lab_panel.visible = false
	root.add_child(_lab_panel)

	_guide_panel = GuidePanel.new()
	_guide_panel.visible = false
	root.add_child(_guide_panel)
	for provider_id in GuideProviders.ids():
		_guide_panel.add_provider(str(provider_id), str(GuideProviders.describe(str(provider_id)).get("name", provider_id)))

	_diag_label = Label.new()
	_diag_label.set_anchors_and_offsets_preset(Control.PRESET_TOP_LEFT)
	_diag_label.offset_left = 20
	_diag_label.offset_top = 78
	_diag_label.add_theme_font_size_override("font_size", 12)
	_diag_label.add_theme_color_override("font_color", AppTheme.ACCENT)
	_diag_label.visible = false
	root.add_child(_diag_label)

	var status := Label.new()
	status.text = "Esc closes panels. F3: renderer and frame timing."
	status.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_RIGHT)
	status.offset_left = -520
	status.offset_top = -18
	status.add_theme_font_size_override("font_size", 11)
	status.add_theme_color_override("font_color", Color(0.45, 0.52, 0.62))
	root.add_child(status)

	_build_boot(root)


func _build_top_bar(root: Control) -> void:
	_top_bar = PanelContainer.new()
	_top_bar.set_anchors_and_offsets_preset(Control.PRESET_TOP_WIDE)
	_top_bar.offset_left = 12
	_top_bar.offset_right = -12
	_top_bar.offset_top = 10
	_top_bar.offset_bottom = 74
	var box := StyleBoxFlat.new()
	box.bg_color = Color(0.055, 0.068, 0.090, 0.94)
	box.set_corner_radius_all(12)
	box.set_content_margin_all(10)
	box.content_margin_left = 18
	box.border_color = Color(0.18, 0.22, 0.29)
	box.set_border_width_all(1)
	_top_bar.add_theme_stylebox_override("panel", box)
	root.add_child(_top_bar)

	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 10)
	_top_bar.add_child(row)

	var title := Label.new()
	title.text = "Living Atlas"
	title.add_theme_font_size_override("font_size", 20)
	title.add_theme_color_override("font_color", AppTheme.INK)
	row.add_child(title)
	var edition := Label.new()
	edition.text = "v%s" % APP_VERSION
	edition.add_theme_font_size_override("font_size", 11)
	edition.add_theme_color_override("font_color", AppTheme.MUTED)
	row.add_child(edition)

	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(spacer)

	for entry in [
		{"id": ROUTE_GLOBE, "label": "Globe"},
		{"id": ROUTE_MUSEUM, "label": "Gallery"},
		{"id": ROUTE_LAB, "label": "Lab"},
	]:
		var button := Button.new()
		button.text = str(entry["label"])
		button.toggle_mode = true
		button.focus_mode = Control.FOCUS_ALL
		var route_id := str(entry["id"])
		button.pressed.connect(func() -> void: _go_route(route_id))
		row.add_child(button)
		_route_buttons[route_id] = button

	_quality_select = OptionButton.new()
	for index in QualityProfile.NAMES.size():
		_quality_select.add_item(str(QualityProfile.NAMES[index]))
	_quality_select.tooltip_text = "Render quality. Compatibility also needs the Compatibility renderer; the launcher can start it."
	_quality_select.item_selected.connect(_on_quality_selected)
	row.add_child(_quality_select)

	_guide_button = Button.new()
	_guide_button.text = "Guide"
	_guide_button.toggle_mode = true
	_guide_button.pressed.connect(_toggle_guide)
	row.add_child(_guide_button)

	_diag_button = Button.new()
	_diag_button.text = "Renderer"
	_diag_button.pressed.connect(func() -> void: _toggle_diagnostics())
	row.add_child(_diag_button)


func _build_globe_hud(root: Control) -> void:
	_globe_hud = Control.new()
	_globe_hud.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_globe_hud.mouse_filter = Control.MOUSE_FILTER_IGNORE
	root.add_child(_globe_hud)

	var scroll := ScrollContainer.new()
	scroll.anchor_left = 0.0
	scroll.anchor_right = 0.0
	scroll.anchor_top = 0.0
	scroll.anchor_bottom = 1.0
	scroll.offset_left = 20
	scroll.offset_right = 440
	scroll.offset_top = 84
	scroll.offset_bottom = -168
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	_globe_hud.add_child(scroll)

	var column := VBoxContainer.new()
	column.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	column.add_theme_constant_override("separation", 10)
	scroll.add_child(column)

	var find_card := PanelContainer.new()
	column.add_child(find_card)
	var find_column := VBoxContainer.new()
	find_column.add_theme_constant_override("separation", 6)
	find_card.add_child(find_column)
	find_column.add_child(AppTheme.heading("Where and when", 18))
	find_column.add_child(AppTheme.caption("Search a place or the exhibit. Spaces, poles and the date line are tested."))
	_search = LineEdit.new()
	_search.placeholder_text = "Search: Fiji, Tonga, Marshall Islands, exhibit"
	_search.text_changed.connect(_filter_search)
	find_column.add_child(_search)
	_result_list = ItemList.new()
	_result_list.custom_minimum_size = Vector2(0, 170)
	_result_list.focus_mode = Control.FOCUS_ALL
	_result_list.item_activated.connect(_on_search_activated)
	_result_list.item_selected.connect(_on_search_selected)
	find_column.add_child(_result_list)

	var legend_card := PanelContainer.new()
	column.add_child(legend_card)
	var legend_column := VBoxContainer.new()
	legend_column.add_theme_constant_override("separation", 3)
	legend_card.add_child(legend_column)
	legend_column.add_child(AppTheme.heading("Legend", 14))
	_add_legend_row(legend_column, AppTheme.ACCENT, "Documented", "an object or record that exists in a collection")
	_add_legend_row(legend_column, AppTheme.BLUE, "Inferred", "dashed line: a schematic drawn from a source, not a route")
	_add_legend_row(legend_column, AppTheme.VIOLET, "Model output", "a result of a model, shown with its assumptions")

	var selected_card := PanelContainer.new()
	column.add_child(selected_card)
	var selected_column := VBoxContainer.new()
	selected_column.add_theme_constant_override("separation", 6)
	selected_card.add_child(selected_column)
	_selected_label = AppTheme.heading("Pacific exhibit", 16)
	_selected_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	selected_column.add_child(_selected_label)
	_selected_body = AppTheme.caption("")
	_selected_body.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	selected_column.add_child(_selected_body)
	var open_row := HBoxContainer.new()
	open_row.add_theme_constant_override("separation", 6)
	var open_gallery := Button.new()
	open_gallery.text = "Open the gallery"
	open_gallery.pressed.connect(func() -> void: _open_gallery())
	open_row.add_child(open_gallery)
	var open_lab := Button.new()
	open_lab.text = "Open the lab"
	open_lab.pressed.connect(func() -> void: _go_route(ROUTE_LAB))
	open_row.add_child(open_lab)
	selected_column.add_child(open_row)

	var claims_card := PanelContainer.new()
	_claims_card = claims_card
	claims_card.anchor_left = 1.0
	claims_card.anchor_right = 1.0
	claims_card.anchor_top = 0.0
	claims_card.anchor_bottom = 1.0
	claims_card.offset_left = -430
	claims_card.offset_right = -20
	claims_card.offset_top = 84
	claims_card.offset_bottom = 470
	_globe_hud.add_child(claims_card)
	var claims_column := VBoxContainer.new()
	claims_column.add_theme_constant_override("separation", 6)
	claims_card.add_child(claims_column)
	claims_column.add_child(AppTheme.heading("Claims and their evidence", 15))
	claims_column.add_child(AppTheme.caption("Colour is the claim type. Confidence is stated, not implied."))
	_claim_list = ItemList.new()
	_claim_list.custom_minimum_size = Vector2(0, 250)
	_claim_list.item_selected.connect(_on_claim_selected)
	claims_column.add_child(_claim_list)
	_claim_detail = RichTextLabel.new()
	_claim_detail.bbcode_enabled = true
	_claim_detail.fit_content = true
	_claim_detail.scroll_active = false
	_claim_detail.custom_minimum_size = Vector2(0, 120)
	claims_column.add_child(_claim_detail)

	_status_label = Label.new()
	_status_label.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_LEFT)
	_status_label.offset_left = 22
	_status_label.offset_top = -172
	_status_label.add_theme_color_override("font_color", AppTheme.ACCENT)
	_status_label.add_theme_font_size_override("font_size", 13)
	_globe_hud.add_child(_status_label)


func _add_legend_row(parent: VBoxContainer, colour: Color, name: String, detail: String) -> void:
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 8)
	var swatch := ColorRect.new()
	swatch.color = colour
	swatch.custom_minimum_size = Vector2(12, 12)
	swatch.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	row.add_child(swatch)
	var label := Label.new()
	label.text = name
	label.add_theme_font_size_override("font_size", 12)
	row.add_child(label)
	var detail_label := Label.new()
	detail_label.text = detail
	detail_label.add_theme_font_size_override("font_size", 11)
	detail_label.add_theme_color_override("font_color", AppTheme.MUTED)
	detail_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	detail_label.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	row.add_child(detail_label)
	parent.add_child(row)


func _build_timeline(root: Control) -> void:
	var holder := PanelContainer.new()
	_timeline_holder = holder
	holder.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_WIDE)
	holder.offset_left = 12
	holder.offset_right = -12
	holder.offset_top = -128
	holder.offset_bottom = -10
	var box := StyleBoxFlat.new()
	box.bg_color = Color(0.055, 0.068, 0.090, 0.94)
	box.set_corner_radius_all(12)
	box.set_content_margin_all(6)
	box.border_color = Color(0.18, 0.22, 0.29)
	box.set_border_width_all(1)
	holder.add_theme_stylebox_override("panel", box)
	root.add_child(holder)

	_timeline = TimelineBar.new()
	_timeline.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_timeline.size_flags_vertical = Control.SIZE_EXPAND_FILL
	holder.add_child(_timeline)


func _build_boot(root: Control) -> void:
	_boot = Control.new()
	_boot.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	root.add_child(_boot)
	var shade := ColorRect.new()
	shade.color = Color(0.014, 0.018, 0.026, 0.97)
	shade.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_boot.add_child(shade)

	var card := PanelContainer.new()
	card.set_anchors_and_offsets_preset(Control.PRESET_CENTER)
	card.offset_left = -430
	card.offset_right = 430
	card.offset_top = -290
	card.offset_bottom = 290
	_boot.add_child(card)
	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", 10)
	card.add_child(column)

	column.add_child(AppTheme.heading("Living Atlas", 30))
	column.add_child(AppTheme.caption("A world atlas, a museum gallery and a cultural-evolution lab. This build ships one Pacific exhibit, one documented object and three models."))
	column.add_child(AppTheme.divider())
	var scroll := ScrollContainer.new()
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	column.add_child(scroll)
	_boot_report = RichTextLabel.new()
	_boot_report.bbcode_enabled = true
	_boot_report.fit_content = true
	_boot_report.scroll_active = false
	_boot_report.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_boot_report.add_theme_font_size_override("font_size", 12)
	scroll.add_child(_boot_report)

	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 10)
	_boot_enter = Button.new()
	_boot_enter.text = "Enter the atlas"
	_boot_enter.focus_mode = Control.FOCUS_ALL
	_boot_enter.pressed.connect(_enter_atlas)
	row.add_child(_boot_enter)
	var quit := Button.new()
	quit.text = "Quit"
	quit.pressed.connect(func() -> void: get_tree().quit())
	row.add_child(quit)
	column.add_child(row)


# --- wiring -----------------------------------------------------------------

func _wire() -> void:
	add_child(router)
	add_child(runner)
	add_child(guide)
	add_child(tour)

	router.route_changed.connect(_on_route_changed)
	globe.marker_activated.connect(_on_marker_activated)
	globe.view_changed.connect(_on_view_changed)
	globe.status_changed.connect(func(text: String) -> void: _status_label.text = text)

	_timeline.set_options(_ids_from(db.packs[0].get("regions", [])) if not db.packs.is_empty() else [], _theme_ids())
	_timeline.set_bands(_bands)
	_timeline.year_changed.connect(_on_year_changed)
	_timeline.filter_changed.connect(_on_filter_changed)
	_timeline.play_state_changed.connect(func(_playing: bool) -> void: pass)

	_museum_panel.hotspot_selected.connect(_select_hotspot)
	_museum_panel.claim_selected.connect(func(claim_id: String) -> void: _select_claim(claim_id, true))
	_museum_panel.back_requested.connect(func() -> void: _go_route(ROUTE_GLOBE))
	_museum_panel.lab_requested.connect(func() -> void: _go_route(ROUTE_LAB))
	_museum_panel.reduced_motion_toggled.connect(_set_reduced_motion)
	_museum_panel.open_url.connect(_open_url)

	_lab_panel.run_requested.connect(_start_run)
	_lab_panel.cancel_requested.connect(func() -> void: runner.cancel())
	_lab_panel.close_requested.connect(func() -> void: _go_route(ROUTE_GLOBE))
	_lab_panel.export_requested.connect(_export_csv)
	_guide_panel.ask_requested.connect(_ask_guide)
	_guide_panel.cancel_requested.connect(func() -> void: guide.cancel())
	_guide_panel.provider_changed.connect(_on_provider_changed)
	_guide_panel.refresh_models_requested.connect(func() -> void: guide.list_models())
	_guide_panel.test_requested.connect(_test_connection)
	_guide_panel.tour_action.connect(_on_tour_action)
	_guide_panel.speak_toggled.connect(_on_speak_toggled)
	_guide_panel.close_requested.connect(_toggle_guide)
	_guide_panel.open_source.connect(_show_source)

	runner.progress_changed.connect(_lab_panel.set_progress)
	runner.finished.connect(_on_run_finished)
	runner.cancelled.connect(func() -> void: _lab_panel.set_status("Cancelling after the current generation..."))

	guide.models_ready.connect(_on_models_ready)
	guide.models_failed.connect(_on_models_failed)
	guide.stream_started.connect(func() -> void:
		_guide_panel.set_streaming(true)
		_guide_panel.set_status("Streaming from %s..." % guide.describe().get("name", "provider")))
	guide.token.connect(_on_token)
	guide.stream_finished.connect(_on_stream_finished)
	guide.stream_failed.connect(_on_stream_failed)
	guide.stream_cancelled.connect(_on_stream_cancelled)

	tour.step_changed.connect(_on_tour_step)
	tour.playback_changed.connect(_guide_panel.set_play_state)
	tour.finished.connect(func() -> void: _guide_panel.set_status("Tour finished. Use Next or Back to revisit a step."))

	_filter_search("")
	_show_exhibit_card("ex_pacific_pulse")
	_fill_claim_list("ex_pacific_pulse")


func _theme_ids() -> Array:
	if db.packs.is_empty():
		return []
	return _ids_from(db.packs[0].get("themes", []))


func _ids_from(entries: Array) -> Array:
	var ids: Array = []
	for entry in entries:
		if entry is Dictionary:
			ids.append(str((entry as Dictionary).get("id", "")))
	return ids


func _apply_settings() -> void:
	var stored_quality := str(settings.get("quality", "cinematic"))
	var method := str(ProjectSettings.get_setting("rendering/renderer/rendering_method", "forward_plus"))
	if method == "gl_compatibility":
		stored_quality = "compatibility"
	quality_preset = QualityProfile.from_id(stored_quality)
	quality = QualityProfile.apply(quality_preset, get_viewport(), globe)
	globe.set_atmosphere_enabled(quality_preset != QualityProfile.Preset.COMPATIBILITY)
	_quality_select.select(quality_preset)
	reduced_motion = bool(settings.get("reduced_motion", false))
	_set_reduced_motion(reduced_motion, false)

	if settings.has("context"):
		var context: Dictionary = settings["context"]
		router.context.from_dict(context)
		_timeline.set_year(router.context.timeline_year, true)
		_state_loaded = true
	if settings.has("provider"):
		var provider: Dictionary = settings["provider"]
		guide.provider_id = str(provider.get("provider_id", GuideProviders.LM_STUDIO))
		guide.base_url = str(provider.get("base_url", ""))
		guide.model = str(provider.get("model", ""))
		_guide_panel.set_provider_values(guide.provider_id, str(GuideProviders.describe(guide.provider_id).get("base", "")), guide.model)
		_guide_panel.set_status("%s selected. Endpoint %s." % [
			str(GuideProviders.describe(guide.provider_id).get("name", "")), GuideProviders.base_url(guide.provider_id)])


func _set_reduced_motion(enabled: bool, persist := true) -> void:
	reduced_motion = enabled
	museum.set_reduced_motion(enabled)
	_museum_panel.set_reduced_motion_state(enabled)
	tour.playing = false if enabled else tour.playing
	if persist:
		settings["reduced_motion"] = enabled
		_save_settings()


# --- routes -----------------------------------------------------------------

func _enter_atlas() -> void:
	_boot.visible = false
	if _state_loaded and not router.context.exhibit_id.is_empty():
		var context := router.context
		if _route_has_media(context.exhibit_id):
			_go_route(ROUTE_GLOBE)
			globe.restore_view(context.return_view)
		else:
			_go_route(ROUTE_GLOBE)
		_select_claim(context.selected_claim_id, true)
		_status_label.text = "Welcome back. Your exhibit and year were restored."
	else:
		_go_route(ROUTE_GLOBE)
		_status_label.text = "Drag to orbit. Wheel to zoom. Pick a marker or search for a place."


func _route_has_media(exhibit_id: String) -> bool:
	return not db.get_exhibit(exhibit_id).get("media", []).is_empty()


func _go_route(route_id: String) -> void:
	if route_id == ROUTE_MUSEUM and router.context.exhibit_id.is_empty():
		router.context.exhibit_id = "ex_pacific_pulse"
	if route_id == ROUTE_MUSEUM:
		_prepare_museum(router.context.exhibit_id)
	router.go(route_id)
	_save_state()


func _on_route_changed(route_id: String, _context: ExhibitContext) -> void:
	var on_globe := route_id == ROUTE_GLOBE or route_id == ROUTE_BOOT
	globe.visible = on_globe or route_id == ROUTE_LAB
	globe.camera.current = on_globe or route_id == ROUTE_LAB
	museum.visible = route_id == ROUTE_MUSEUM
	museum.set_camera_active(route_id == ROUTE_MUSEUM)
	_globe_hud.visible = route_id == ROUTE_GLOBE
	if _claims_card != null:
		_claims_card.visible = route_id == ROUTE_GLOBE and not _guide_panel.visible
	_timeline_holder.visible = route_id == ROUTE_GLOBE
	_museum_panel.visible = route_id == ROUTE_MUSEUM
	_lab_panel.visible = route_id == ROUTE_LAB
	_top_bar.visible = route_id != ROUTE_BOOT
	for key in _route_buttons.keys():
		var button: Button = _route_buttons[key]
		button.set_pressed_no_signal(str(key) == route_id)
	if route_id == ROUTE_LAB:
		_lab_panel.set_status("Choose a model, set the seed and press Run.")
	_prepare_museum_state()
	_save_state()


func _prepare_museum(exhibit_id: String) -> void:
	var exhibit := db.get_exhibit(exhibit_id)
	if exhibit.is_empty():
		return
	var media_list: Array = exhibit.get("media", [])
	router.context.exhibit_id = exhibit_id
	if media_list.is_empty():
		museum.set_media({})
		_museum_panel.show_media({})
		return
	var media: Dictionary = media_list[0]
	if not router.context.active_media_id.is_empty():
		var found := db.get_media(exhibit_id, router.context.active_media_id)
		if not found.is_empty():
			media = found
	router.context.active_media_id = str(media.get("id", ""))
	museum.set_media(media)
	_museum_panel.show_media(media)
	_museum_panel.show_exhibit(exhibit)
	_museum_panel.select_claim(router.context.selected_claim_id, true)
	if not router.context.active_hotspot_id.is_empty():
		_select_hotspot(router.context.active_hotspot_id)
	elif not media.get("hotspots", []).is_empty():
		var first: Dictionary = (media["hotspots"] as Array)[0]
		router.context.active_hotspot_id = str(first.get("id", ""))
		_museum_panel.set_annotation(first)


func _prepare_museum_state() -> void:
	if router.current_route == ROUTE_MUSEUM:
		_prepare_museum(router.context.exhibit_id)


func _on_marker_activated(point_id: String) -> void:
	if db.places.has(point_id):
		var place: Dictionary = db.places[point_id]
		globe.fly_to(float(place.get("lat", 0.0)), float(place.get("lon", 0.0)), 21.0, 1.2)
		_selected_label.text = str(place.get("label", point_id))
		_selected_body.text = "%s\nPrecision: about %d km. %s\nRecorded as a place, not as a dated event." % [
			str(place.get("region", "")).replace("_", " ").capitalize(),
			int(place.get("precision_km", 0)), str(place.get("note", ""))]
		_status_label.text = "Place: %s. Not a claim and not a date." % str(place.get("label", ""))
		return
	_show_exhibit_card(point_id)
	_go_route(ROUTE_MUSEUM)


func _show_exhibit_card(exhibit_id: String) -> void:
	var exhibit := db.get_exhibit(exhibit_id)
	if exhibit.is_empty():
		return
	router.context.exhibit_id = exhibit_id
	var range_data: Dictionary = exhibit.get("date_range", {})
	var location: Dictionary = exhibit.get("location", {})
	_selected_label.text = str(exhibit.get("title", exhibit_id))
	_selected_body.text = "%s\nLocation: %s, precision about %d km (%s)\nTheme: %s" % [
		AtlasMath.format_range(int(range_data.get("start", 0)), int(range_data.get("end", 0))),
		_flatten(str(location.get("status", ""))),
		int(location.get("precision_km", 0)),
		str(exhibit.get("region", "")).replace("_", " "),
		str(exhibit.get("theme", "")).replace("_", " "),
	]
	_timeline.set_year(router.context.timeline_year, true)
	_fill_claim_list(exhibit_id)


func _flatten(text: String) -> String:
	return text.replace(":", " -")


func _fill_claim_list(exhibit_id: String) -> void:
	_claim_list.clear()
	for claim in db.claims_for_exhibit(exhibit_id):
		var index := _claim_list.add_item("%s · %s (%s)" % [
			AppTheme.type_label(str(claim.get("claim_type", ""))),
			str(claim.get("short_label", claim.get("id", ""))),
			str(claim.get("confidence", "")),
		])
		_claim_list.set_item_metadata(index, str(claim.get("id", "")))
		_claim_list.set_item_custom_fg_color(index, AppTheme.type_color(str(claim.get("claim_type", ""))))


func _select_claim(claim_id: String, silent := false) -> void:
	if claim_id.is_empty():
		return
	router.context.selected_claim_id = claim_id
	var claim := db.get_claim(router.context.exhibit_id, claim_id)
	if claim.is_empty():
		return
	var detail := PackedStringArray()
	detail.append("[b]%s[/b] (%s, confidence %s)" % [
		AppTheme.type_label(str(claim.get("claim_type", ""))), str(claim.get("id", "")), str(claim.get("confidence", ""))])
	detail.append(str(claim.get("text", "")))
	detail.append("[color=#9cb0c6]Locator: %s[/color]" % str(claim.get("locator", "none")))
	var sources := db.sources_for_claim(claim)
	for source in sources:
		detail.append("[color=#73b8fa]Source:[/color] %s (%s) — %s" % [
			str(source.get("title", "")), str(source.get("year", "")), str(source.get("url", ""))])
	var competing: Array = claim.get("competing", [])
	for other in competing:
		detail.append("[color=#f9c759]Competing view:[/color] " + str(other))
	var range_data: Dictionary = claim.get("date_range", {})
	if range_data.has("start"):
		detail.append("[color=#9cb0c6]Date window: %s (%s)[/color]" % [
			AtlasMath.format_range(int(range_data.get("start", 0)), int(range_data.get("end", 0))),
			str(range_data.get("basis", ""))])
	_claim_detail.text = "\n".join(detail)
	if not silent:
		for index in _claim_list.item_count:
			if str(_claim_list.get_item_metadata(index)) == claim_id:
				_claim_list.select(index)
				break
	_museum_panel.select_claim(claim_id, true)


# --- globe and timeline -----------------------------------------------------

func _on_view_changed(view: Dictionary) -> void:
	router.context.return_view = view
	router.context.return_route = router.current_route


func _on_year_changed(year: int) -> void:
	router.context.timeline_year = year
	var exhibit := db.get_exhibit(router.context.exhibit_id)
	var visible_claims: Array = []
	for claim in exhibit.get("claims", []):
		var range_data: Dictionary = claim.get("date_range", {})
		if not range_data.has("start"):
			continue
		if int(range_data.get("start", 0)) <= year + 60 and int(range_data.get("end", 0)) >= year - 60:
			visible_claims.append(str(claim.get("id", "")))
	_status_label.text = "%s · %d claim(s) in this window" % [AtlasMath.format_year(year), visible_claims.size()]
	_save_state()


func _on_filter_changed(region: String, topic: String) -> void:
	router.context.filter_region = region
	router.context.filter_topic = topic
	_filter_search(_search.text)
	_save_state()


func _filter_search(text: String) -> void:
	_result_list.clear()
	_search_entries.clear()
	var needle := text.strip_edges().to_lower()
	for exhibit_id in db.exhibit_ids():
		var exhibit := db.get_exhibit(str(exhibit_id))
		if not _passes_filters(exhibit):
			continue
		var title := str(exhibit.get("title", exhibit_id))
		if needle.is_empty() or title.to_lower().contains(needle):
			var index := _result_list.add_item("Exhibit · " + title)
			_result_list.set_item_metadata(index, {"kind": "exhibit", "id": str(exhibit_id)})
			_result_list.set_item_custom_fg_color(index, AppTheme.ACCENT)
			_search_entries.append({"kind": "exhibit", "id": str(exhibit_id)})

	var place_ids: Array = db.places.keys()
	place_ids.sort()
	for place_id in place_ids:
		var place: Dictionary = db.places[place_id]
		if not _passes_region(str(place.get("region", "all"))):
			continue
		var label := str(place.get("label", place_id))
		if needle.is_empty() or label.to_lower().contains(needle):
			var index := _result_list.add_item("Place · " + label)
			_result_list.set_item_metadata(index, {"kind": "place", "id": str(place_id)})
			_search_entries.append({"kind": "place", "id": str(place_id)})


func _passes_region(region: String) -> bool:
	return router.context.filter_region == "all" or region == router.context.filter_region


func _passes_filters(exhibit: Dictionary) -> bool:
	var region_ok := router.context.filter_region == "all" or str(exhibit.get("region", "")) == router.context.filter_region
	var topic_ok := router.context.filter_topic == "all" or str(exhibit.get("theme", "")) == router.context.filter_topic
	return region_ok and topic_ok


func _on_search_activated(index: int) -> void:
	_on_search_selected(index)
	var entry: Dictionary = _result_list.get_item_metadata(index)
	if str(entry.get("kind", "")) == "exhibit":
		_open_gallery()
	else:
		_go_route(ROUTE_GLOBE)
		_on_marker_activated(str(entry.get("id", "")))


func _on_search_selected(index: int) -> void:
	var entry: Dictionary = _result_list.get_item_metadata(index)
	if str(entry.get("kind", "")) == "place":
		var place: Dictionary = db.places.get(str(entry.get("id", "")), {})
		if not place.is_empty():
			globe.fly_to(float(place.get("lat", 0.0)), float(place.get("lon", 0.0)), 22.0, 1.1)
			_status_label.text = "Flying to %s" % str(place.get("label", ""))


func _open_gallery() -> void:
	_prepare_museum(router.context.exhibit_id)
	_go_route(ROUTE_MUSEUM)


func _on_claim_selected(index: int) -> void:
	var claim_id := str(_claim_list.get_item_metadata(index))
	_select_claim(claim_id, true)


# --- museum -----------------------------------------------------------------

func _select_hotspot(hotspot_id: String) -> void:
	var exhibit := db.get_exhibit(router.context.exhibit_id)
	var media: Dictionary = {}
	for candidate in exhibit.get("media", []):
		if not db.get_media_hotspot(candidate, hotspot_id).is_empty():
			media = candidate
			break
	if media.is_empty():
		return
	var hotspot := db.get_media_hotspot(media, hotspot_id)
	router.context.active_hotspot_id = hotspot_id
	router.context.active_media_id = str(media.get("id", ""))
	_museum_panel.set_annotation(hotspot)
	var claims: Array = hotspot.get("claim_ids", [])
	if not claims.is_empty():
		_select_claim(str(claims[0]), true)
	_status_label.text = "Hotspot %s: %s" % [str(hotspot.get("marker", "")), str(hotspot.get("title", ""))]


func _open_url(url: String) -> void:
	if url.is_empty():
		return
	var error := OS.shell_open(url)
	if error != OK:
		_status_label.text = "Could not open a browser. The address is: %s" % url


func _show_source(source_id: String) -> void:
	var source := db.get_source(source_id)
	if source.is_empty():
		_status_label.text = "No source with id %s in this pack." % source_id
		return
	_status_label.text = "%s (%s). %s" % [str(source.get("title", "")), str(source.get("year", "")), str(source.get("url", ""))]
	_open_url(str(source.get("url", "")))


# --- lab --------------------------------------------------------------------

func _start_run(model_id: String, params: Dictionary, seed_value: int, generations: int) -> void:
	_lab_panel.set_status("Running %s with seed %d..." % [model_id, seed_value])
	runner.start(model_id, params, seed_value, generations)


func _on_run_finished(result: Dictionary) -> void:
	_lab_panel.show_result(result)
	if _lab_panel.compare_enabled() and not result.has("error") and not bool(result.get("cancelled", false)):
		var baseline_seed := int(result.get("seed", 1))
		var baseline_generations := int(result.get("generations", 40))
		var model_id := str(result.get("model_id", ""))
		var baseline_result: Dictionary
		match model_id:
			IteratedLearning.MODEL_ID:
				baseline_result = IteratedLearning.baseline(baseline_seed, baseline_generations)
			DiffusionModel.MODEL_ID:
				baseline_result = DiffusionModel.run({"nodes": 60, "neighbours": 4, "copy_rate": 1.0, "innovation": 0.0}, baseline_seed, baseline_generations)
			InnovationModel.MODEL_ID:
				baseline_result = InnovationModel.run({"population": 200, "fidelity": 1.0, "innovation_rate": 0.02}, baseline_seed, baseline_generations)
			_:
				baseline_result = {}
		if not baseline_result.is_empty():
			_lab_panel.show_baseline(baseline_result)


func _export_csv(result: Dictionary) -> void:
	var directory := "user://exports"
	DirAccess.make_dir_recursive_absolute(directory)
	var stamp := Time.get_datetime_string_from_system(true).replace(":", "").replace("-", "").replace("T", "_")
	var file_name := "%s_seed%d_%s.csv" % [str(result.get("model_id", "run")), int(result.get("seed", 0)), stamp]
	var path := directory.path_join(file_name)
	var error := LabCSV.write_file(path, result)
	if error == OK:
		_lab_panel.set_status("Exported to %s" % ProjectSettings.globalize_path(path))
	else:
		_lab_panel.set_status("Export failed: %s" % error_string(error))


# --- guide ------------------------------------------------------------------

func _toggle_guide() -> void:
	_guide_panel.visible = not _guide_panel.visible
	_guide_button.set_pressed_no_signal(_guide_panel.visible)
	if _claims_card != null:
		_claims_card.visible = router.current_route == ROUTE_GLOBE and not _guide_panel.visible
	if _guide_panel.visible:
		_guide_panel.set_status(_guide_status_text())


func _guide_status_text() -> String:
	var described := guide.describe()
	var state := "ready" if guide.has_key() else "needs a key"
	return "%s · %s · %s" % [str(described.get("name", "")), str(described.get("base_url", "")), state]


func _on_provider_changed(provider_id: String, base_url: String, model: String, key: String) -> void:
	guide.provider_id = provider_id
	guide.base_url = base_url
	guide.model = model
	guide.set_api_key(key)
	_guide_panel.set_status(_guide_status_text())
	settings["provider"] = {"provider_id": provider_id, "base_url": base_url, "model": model}
	_save_settings()
	guide.list_models()


func _on_models_ready(models: Array) -> void:
	_guide_panel.set_models(models, guide.model)
	if guide.model.is_empty():
		guide.model = str(models[0])
		settings["provider"] = {"provider_id": guide.provider_id, "base_url": guide.base_url, "model": guide.model}
		_save_settings()
	_guide_panel.set_status("Found %d model(s). Test the connection, then ask a question." % models.size())
	_lab_panel.set_status("Lab ready.")


func _on_models_failed(message: String) -> void:
	_guide_panel.set_status("No model server: %s. The exhibit and the tour work without it." % message, true)


func _test_connection() -> void:
	_testing_connection = true
	_guide_panel.set_status("Testing %s at %s..." % [str(guide.describe().get("name", "")), str(guide.describe().get("base_url", ""))])
	guide.start_with(PromptBuilder.connection_test(), [])


func _ask_guide(question: String) -> void:
	if guide.is_streaming():
		return
	var exhibit_id := router.context.exhibit_id
	if exhibit_id.is_empty():
		exhibit_id = "ex_pacific_pulse"
	var claim_ids: Array = []
	if not router.context.selected_claim_id.is_empty():
		claim_ids.append(router.context.selected_claim_id)
	else:
		for claim in db.claims_for_exhibit(exhibit_id):
			claim_ids.append(str(claim.get("id", "")))
	var built := PromptBuilder.build(db, exhibit_id, claim_ids, _guide_panel.level(), question)
	if built.get("messages", []).is_empty():
		_guide_panel.show_error("the exhibit has no content to ground an answer")
		return
	_allowed_sources = built.get("allowed_source_ids", [])
	_pending_question = question
	_guide_panel.begin_answer(question)
	_guide_panel.set_streaming(true)
	Speech.stop(Speech.UTTERANCE_GUIDE)
	guide.start_with(built.get("messages", []), _allowed_sources)


func _on_token(text: String) -> void:
	if _testing_connection:
		return
	_guide_panel.append_token(text)


func _on_stream_finished(result: Dictionary) -> void:
	if _testing_connection:
		_testing_connection = false
		_guide_panel.set_status("Connection test: the model answered. %d characters received." % str(result.get("text", "")).length())
		return
	var validated := CitationGuard.validate(str(result.get("text", "")), _allowed_sources)
	var sources: Array = []
	for source_id in validated.get("used", []):
		var source := db.get_source(str(source_id))
		if not source.is_empty():
			sources.append(source)
	_guide_panel.set_streaming(false)
	_guide_panel.show_answer(validated, sources, CitationGuard.is_grounded(validated))
	_guide_panel.set_status("Answered by %s (%s)." % [str(result.get("model", "")), str(result.get("provider", ""))])
	# Keep the guide's citations visible: the sources list is in the panel.


func _on_stream_failed(message: String) -> void:
	if _testing_connection:
		_testing_connection = false
		_guide_panel.set_status("Connection test failed: %s" % message, true)
		return
	_guide_panel.show_error(message)
	_guide_panel.set_status("Offline. The exhibit and the scripted tour still work.", true)


func _on_stream_cancelled() -> void:
	if _testing_connection:
		_testing_connection = false
		_guide_panel.set_status("Connection test cancelled.")
		return
	_guide_panel.set_streaming(false)
	_guide_panel.set_status("Cancelled. No text was saved.")


# --- tour -------------------------------------------------------------------

func _on_tour_action(action: String) -> void:
	if not _guide_panel.visible:
		_toggle_guide()
	var exhibit := db.get_exhibit(router.context.exhibit_id)
	var tour_data: Dictionary = exhibit.get("tour", {})
	if tour_data.is_empty():
		_guide_panel.set_status("This exhibit has no scripted tour.", true)
		return
	if tour.step_count() == 0 or str(tour.tour.get("id", "")) != str(tour_data.get("id", "")):
		tour.load_tour(tour_data)
	match action:
		"start":
			tour.start()
			_guide_panel.set_play_state(true)
			if reduced_motion:
				tour.playing = false
				_guide_panel.set_status("Reduced motion is on, so the tour waits for Next.")
		"play":
			tour.toggle_play()
		"next":
			tour.next()
		"back":
			tour.previous()
		"replay":
			_speak_step(tour.current())
	var parts := action.split(":")
	if parts.size() == 2 and parts[0] == "speed":
		tour.speed = clampf(float(parts[1]), 0.25, 4.0)
		_guide_panel.set_status("Tour speed set to %.2fx." % tour.speed)


func _on_tour_step(index: int, step: Dictionary) -> void:
	var patch := {"exhibit_id": router.context.exhibit_id}
	if step.has("claim_id"):
		patch["selected_claim_id"] = str(step["claim_id"])
	if step.has("media_id"):
		patch["active_media_id"] = str(step["media_id"])
	if step.has("hotspot_id"):
		patch["active_hotspot_id"] = str(step["hotspot_id"])
	if step.has("year"):
		patch["timeline_year"] = int(step["year"])
	var route_id := str(step.get("route", ROUTE_GLOBE))
	if route_id == ROUTE_MUSEUM:
		router.context.active_media_id = str(step.get("media_id", router.context.active_media_id))
		router.context.active_hotspot_id = str(step.get("hotspot_id", router.context.active_hotspot_id))
		_prepare_museum(router.context.exhibit_id)
	router.go(route_id, patch)
	if step.has("year"):
		_timeline.set_year(int(step["year"]), true)
	if step.has("fly_to") and route_id == ROUTE_GLOBE:
		var fly: Dictionary = step["fly_to"]
		globe.fly_to(float(fly.get("lat", 0.0)), float(fly.get("lon", 0.0)), float(fly.get("distance", 34.0)), 1.4)
	if step.has("media_id") or step.has("hotspot_id"):
		_prepare_museum(router.context.exhibit_id)
	if step.has("hotspot_id"):
		_select_hotspot(str(step["hotspot_id"]))
	if step.has("claim_id"):
		_select_claim(str(step["claim_id"]), true)
	_guide_panel.show_tour_step(index, step, tour.step_count())
	_guide_panel.set_play_state(tour.playing)
	_speak_step(step)


func _speak_step(step: Dictionary) -> void:
	if not _guide_panel.speak_enabled():
		return
	var caption := str(step.get("caption", ""))
	if Speech.available():
		Speech.stop(Speech.UTTERANCE_TOUR)
		_tour_speaking = Speech.speak(caption, Speech.UTTERANCE_TOUR, 1.0)
	else:
		_guide_panel.set_status("No system voice found. Captions are shown instead.")


func _on_speak_toggled(enabled: bool) -> void:
	settings["speak_captions"] = enabled
	_save_settings()
	if not enabled:
		Speech.stop(Speech.UTTERANCE_TOUR)
	else:
		_speak_step(tour.current())


# --- persistence ------------------------------------------------------------

func _save_state() -> void:
	settings["quality"] = QualityProfile.id_of(quality_preset)
	call_deferred("save_now")


func _save_settings() -> void:
	Persistence.save_settings(settings)


func save_now() -> void:
	if not is_inside_tree():
		return
	var now := Time.get_ticks_msec()
	if _last_save_ms > 0 and now - _last_save_ms < 1200:
		return
	_last_save_ms = now
	var state := {
		"context": router.context.to_dict(),
		"route": router.current_route,
	}
	Persistence.save_state(state)


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST or what == NOTIFICATION_PREDELETE:
		save_now()


# --- diagnostics and screenshots -------------------------------------------

func _toggle_diagnostics() -> void:
	_diag_label.visible = not _diag_label.visible


func _unhandled_input(event: InputEvent) -> void:
	if not (event is InputEventKey) or not event.pressed or event.echo:
		return
	var key := (event as InputEventKey).keycode
	match key:
		KEY_G:
			_toggle_guide()
		KEY_F3:
			_toggle_diagnostics()
		KEY_ESCAPE:
			if _guide_panel.visible:
				_toggle_guide()
			elif router.current_route != ROUTE_GLOBE:
				_go_route(ROUTE_GLOBE)
		KEY_1, KEY_2, KEY_3:
			if router.current_route == ROUTE_MUSEUM:
				var media := db.get_media(router.context.exhibit_id, router.context.active_media_id)
				var hotspots: Array = media.get("hotspots", [])
				var index := key - KEY_1
				if index >= 0 and index < hotspots.size():
					_select_hotspot(str(hotspots[index].get("id", "")))


func _process(delta: float) -> void:
	diag.record_frame(delta)
	if _diag_label.visible:
		_diag_label.text = diag.summary(quality)
	if not _shot_path.is_empty():
		_shot_frames += 1
		if _shot_frames == 120:
			_capture_shot()


func _on_quality_selected(index: int) -> void:
	quality_preset = index
	quality = QualityProfile.apply(quality_preset, get_viewport(), globe)
	globe.set_atmosphere_enabled(quality_preset != QualityProfile.Preset.COMPATIBILITY)
	settings["quality"] = QualityProfile.id_of(quality_preset)
	_save_settings()
	var method := str(ProjectSettings.get_setting("rendering/renderer/rendering_method", "forward_plus"))
	if quality_preset == QualityProfile.Preset.COMPATIBILITY and method != "gl_compatibility":
		_status_label.text = "Compatibility settings applied (render scale 0.75, no MSAA/TAA, atmosphere off). For the Compatibility renderer, relaunch with --rendering-method gl_compatibility; tools/launch.sh does it for you."
	else:
		_status_label.text = "%s: render scale %.2f, MSAA %s." % [
			str(quality.get("name", "")), float(quality.get("render_scale", 1.0)), str(quality.get("msaa", "off"))]


func _read_shot_args() -> void:
	var args := OS.get_cmdline_args()
	args.append_array(OS.get_cmdline_user_args())
	for arg in args:
		if arg.begins_with("--shot="):
			_shot_path = arg.substr(7)
		elif arg.begins_with("--shot-view="):
			_shot_view = arg.substr(12)
		elif arg.begins_with("--tour-step="):
			_shot_step = int(arg.substr(12))


func _prepare_shot_state() -> void:
	_go_route(ROUTE_GLOBE)
	_status_label.text = ""
	# Screenshots are also the frame-timing measurement, so vsync is off here.
	DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)
	match _shot_view:
		"museum":
			_prepare_museum("ex_pacific_pulse")
			_go_route(ROUTE_MUSEUM)
			_select_hotspot("hs_shells")
			_select_claim("claim_object_gap", true)
		"lab":
			_go_route(ROUTE_LAB)
			var result := IteratedLearning.run(IteratedLearning.default_params(), 7, 40)
			on_shot_lab(result)
		"guide":
			_toggle_guide()
			_guide_panel.show_error("connection refused by 127.0.0.1:1234 (no model server was started)")
			_guide_panel.set_status("No model server connected. The tour, the exhibit and the lab still work.", true)
			_guide_panel.set_play_state(true)
			var shot_steps: Array = db.get_exhibit("ex_pacific_pulse").get("tour", {}).get("steps", [])
			if shot_steps.size() > 1:
				_guide_panel.show_tour_step(1, shot_steps[1], shot_steps.size())
		_:
			globe.fly_to(6.0, 168.0, 34.0, 0.0)
			_timeline.set_year(-3200, true)


func on_shot_lab(result: Dictionary) -> void:
	_lab_panel.show_result(result)
	_lab_panel.show_baseline(IteratedLearning.baseline(7, 40))


func _capture_shot() -> void:
	await RenderingServer.frame_post_draw
	var image := get_viewport().get_texture().get_image()
	var error := image.save_png(_shot_path)
	print(diag.summary(quality))
	if error == OK:
		print("saved screenshot: ", _shot_path)
	else:
		printerr("screenshot failed: ", error_string(error))
	get_tree().quit()
