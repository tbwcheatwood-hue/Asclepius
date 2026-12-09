extends Node

## Living Atlas: the shell.
##
## This file does four things: bootstrap the world, wire the controllers, route
## between them, and persist the learner's place. Everything else lives in a
## controller (globe, museum, lab, guide) or in a core object (content, router,
## state, quality, diagnostics).

const ROUTE_BOOT := "boot"
const ROUTE_GLOBE := "globe"
const ROUTE_MUSEUM := "museum"
const ROUTE_LAB := "lab"
const APP_VERSION := "0.2.0"

var db := ContentDB.new()
var state := AppState.new()
var router := SceneRouter.new()
var globe_view := GlobeView.new()
var museum_view := MuseumView.new()
var lab_runner := LabRunner.new()
var guide_service := GuideService.new()
var tour := TourRunner.new()
var diag := Diagnostics.new()

var globe: GlobeController
var museum: MuseumController
var lab: LabController
var guide: GuideController

var settings := {}
var quality: Dictionary = {}
var quality_preset := QualityProfile.Preset.CINEMATIC
var reduced_motion := false

var _ui: CanvasLayer
var _root: Control
var _top_bar: PanelContainer
var _route_buttons := {}
var _quality_select: OptionButton
var _packs_button: Button
var _guide_button: Button
var _diag_button: Button
var _toggle_button: Button
var _boot: Control
var _boot_report: RichTextLabel
var _boot_enter: Button
var _hud_root: Control
var _timeline: TimelineBar
var _timeline_holder: PanelContainer
var _shell_status: Label
var _museum_panel: MuseumPanel
var _lab_panel: LabPanel
var _guide_panel: GuidePanel
var _pack_manager: PackManager
var _diag_label: Label

var _shot_path := ""
var _shot_view := ""
var _shot_step := -1
var _shot_frames := 0
var _last_save_ms := 0
var _restored := false
var _palette: CommandPalette
var _high_contrast := false


func _ready() -> void:
	settings = Persistence.load_settings()
	_load_content()
	_build_world()
	_build_ui()
	_build_controllers()
	_wire()
	_apply_settings()
	_read_shot_args()

	if _shot_path.is_empty() or _shot_view == "boot":
		_show_boot()
	else:
		_boot.visible = false
		_prepare_shot_state()


# --- content ----------------------------------------------------------------

func _load_content() -> void:
	var report := db.load_all()
	if not bool(report.get("ok", false)):
		push_warning("content validation failed: %d error(s)" % int(report.get("error_count", 0)))
	var stored = settings.get("active_packs", [])
	if stored is Array and not (stored as Array).is_empty():
		db.set_active_packs(stored)
	state.set_packs(db.active_pack_ids)


func _reload_content(active_ids: Array = []) -> void:
	db.load_all()
	db.set_active_packs(active_ids if not active_ids.is_empty() else db.active_pack_ids.duplicate())
	state.set_packs(db.active_pack_ids)
	if not db.exhibit_ids().is_empty() and db.get_exhibit(state.exhibit_id).is_empty():
		state.select_artifact(str(db.exhibit_ids()[0]), "", "")
	globe.refresh()
	if lab != null:
		lab.refresh_presets()
	if guide != null:
		guide.refresh_index()
	_show_boot_report()
	_save_state()


# --- world -------------------------------------------------------------------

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

	world.add_child(globe_view)
	world.add_child(museum_view)


# --- ui ----------------------------------------------------------------------

func _build_ui() -> void:
	_ui = CanvasLayer.new()
	_ui.name = "UI"
	add_child(_ui)

	_root = Control.new()
	_root.name = "Root"
	_root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_root.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_root.theme = AppTheme.build()
	_ui.add_child(_root)

	_build_top_bar()
	_hud_root = Control.new()
	_hud_root.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_hud_root.mouse_filter = Control.MOUSE_FILTER_IGNORE
	_root.add_child(_hud_root)

	_build_timeline()

	museum_view.visible = false
	_museum_panel = MuseumPanel.new()
	_museum_panel.visible = false
	_root.add_child(_museum_panel)

	_lab_panel = LabPanel.new()
	_lab_panel.visible = false
	_root.add_child(_lab_panel)

	_guide_panel = GuidePanel.new()
	_guide_panel.visible = false
	_root.add_child(_guide_panel)

	_pack_manager = PackManager.new()
	_root.add_child(_pack_manager)

	_palette = CommandPalette.new()
	_palette.name = "CommandPalette"
	_root.add_child(_palette)
	_palette.setup(db)

	_diag_label = Label.new()
	_diag_label.set_anchors_and_offsets_preset(Control.PRESET_TOP_LEFT)
	_diag_label.offset_left = 20
	_diag_label.offset_top = 78
	_diag_label.add_theme_font_size_override("font_size", 12)
	_diag_label.add_theme_color_override("font_color", AppTheme.ACCENT)
	_diag_label.visible = false
	_root.add_child(_diag_label)

	_shell_status = Label.new()
	_shell_status.text = "Esc closes panels. F3: renderer and frame timing. Ctrl+K: command palette."
	_shell_status.set_anchors_and_offsets_preset(Control.PRESET_BOTTOM_RIGHT)
	_shell_status.offset_left = -620
	_shell_status.offset_top = -152
	_shell_status.offset_bottom = -134
	_shell_status.add_theme_font_size_override("font_size", 11)
	_shell_status.add_theme_color_override("font_color", Color(0.45, 0.52, 0.62))
	_root.add_child(_shell_status)

	_build_boot()


func _build_top_bar() -> void:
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
	_root.add_child(_top_bar)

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

	_packs_button = Button.new()
	_packs_button.text = "Packs"
	_packs_button.tooltip_text = "Active packs, validation diagnostics, import"
	_packs_button.pressed.connect(func() -> void: _pack_manager.open())
	row.add_child(_packs_button)

	_quality_select = OptionButton.new()
	for index in QualityProfile.NAMES.size():
		_quality_select.add_item(str(QualityProfile.NAMES[index]))
	_quality_select.tooltip_text = "Render quality. Compatibility also needs the Compatibility renderer; the launcher can start it."
	_quality_select.item_selected.connect(_on_quality_selected)
	row.add_child(_quality_select)

	_guide_button = Button.new()
	_guide_button.text = "Guide"
	_guide_button.toggle_mode = true
	_guide_button.pressed.connect(func() -> void: guide.toggle())
	row.add_child(_guide_button)

	_diag_button = Button.new()
	_diag_button.text = "Renderer"
	_diag_button.pressed.connect(_toggle_diagnostics)
	row.add_child(_diag_button)


func _build_timeline() -> void:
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
	_root.add_child(holder)

	_timeline = TimelineBar.new()
	_timeline.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_timeline.size_flags_vertical = Control.SIZE_EXPAND_FILL
	holder.add_child(_timeline)


func _build_boot() -> void:
	_boot = Control.new()
	_boot.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_root.add_child(_boot)
	var shade := ColorRect.new()
	shade.color = Color(0.014, 0.018, 0.026, 0.97)
	shade.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	_boot.add_child(shade)

	var card := PanelContainer.new()
	card.set_anchors_and_offsets_preset(Control.PRESET_CENTER)
	card.offset_left = -450
	card.offset_right = 450
	card.offset_top = -310
	card.offset_bottom = 310
	_boot.add_child(card)
	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", 10)
	card.add_child(column)

	column.add_child(AppTheme.heading("Living Atlas", 30))
	column.add_child(AppTheme.caption("A world atlas, a museum gallery and a cultural-evolution lab. Every active pack brings its own sources, places, objects, routes and models."))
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
	var packs := Button.new()
	packs.text = "Packs"
	packs.pressed.connect(func() -> void: _pack_manager.open())
	row.add_child(packs)
	var quit := Button.new()
	quit.text = "Quit"
	quit.pressed.connect(func() -> void: get_tree().quit())
	row.add_child(quit)
	column.add_child(row)


func _show_boot() -> void:
	router.current_route = ROUTE_BOOT
	_boot.visible = true
	_show_boot_report()


func _show_boot_report() -> void:
	if _boot_report == null:
		return
	var lines := PackedStringArray()
	lines.append("[b]Content packs[/b]")
	if db.all_packs.is_empty():
		lines.append("[color=#f0786b]No packs loaded.[/color]")
	for pack in db.all_packs:
		var pack_id := str(pack.get("pack_id", "?"))
		var meta := db.get_pack_meta(pack_id)
		var state_text := "active" if db.active_pack_ids.has(pack_id) else "off"
		lines.append("%s v%s - %s [color=#9cb0c6](%s, %s)[/color]" % [
			pack_id, str(pack.get("pack_version", "?")), str(pack.get("title", "")), state_text,
			str(meta.get("origin", "shipped"))])
	var errors: Array = db.report.get("errors", [])
	var warnings: Array = db.report.get("warnings", [])
	lines.append("")
	if errors.is_empty():
		lines.append("[color=#78d9a6]Validator: pass. %d warning(s).[/color]" % warnings.size())
	else:
		lines.append("[color=#f0786b]Validator: %d error(s). The atlas will not open.[/color]" % errors.size())
		for error in errors:
			lines.append("  - " + str(error))
	var shown_warnings := 0
	for warning in warnings:
		if shown_warnings >= 12:
			lines.append("[color=#9cb0c6]  … %d more warning(s) in the pack manager.[/color]" % (warnings.size() - shown_warnings))
			break
		lines.append("[color=#f9c759]  ! %s[/color]" % str(warning))
		shown_warnings += 1

	lines.append("")
	lines.append("[b]What is loaded[/b]")
	lines.append("%d exhibit(s), %d place(s), %d route(s), %d lab preset(s), %d source(s)." % [
		db.exhibits.size(), db.places.size(), db.routes.size(), db.lab_presets.size(), db.sources.size()])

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
	lines.append("Drag to orbit. Wheel to zoom. Arrow keys or WASD to move. R resets. Tab moves between controls.")
	lines.append("1 2 3 in the gallery select a hotspot. G opens the guide. F3 shows frame timing. Ctrl+K searches everything.")

	_boot_report.text = "\n".join(lines)
	_boot_enter.disabled = not errors.is_empty()
	_boot_enter.text = "Content needs fixing" if _boot_enter.disabled else "Enter the atlas"


# --- controllers -------------------------------------------------------------

func _build_controllers() -> void:
	globe = GlobeController.new()
	globe.name = "GlobeController"
	add_child(globe)
	globe.setup(db, state, globe_view, _timeline, _hud_root)

	museum = MuseumController.new()
	museum.name = "MuseumController"
	add_child(museum)
	museum.setup(db, state, museum_view, _museum_panel)

	lab = LabController.new()
	lab.name = "LabController"
	add_child(lab)
	lab.setup(db, state, _lab_panel, lab_runner)

	guide = GuideController.new()
	guide.name = "GuideController"
	add_child(guide)
	guide.setup(db, state, guide_service, _guide_panel, tour)

	_pack_manager.setup(db)
	guide.apply_settings(settings)


func _wire() -> void:
	add_child(router)
	if lab_runner.get_parent() == null:
		add_child(lab_runner)
	if guide_service.get_parent() == null:
		add_child(guide_service)
	if tour.get_parent() == null:
		add_child(tour)

	router.route_changed.connect(_on_route_changed)

	globe.route_requested.connect(func(route_id: String) -> void: _go_route(route_id))
	globe.exhibit_chosen.connect(func(exhibit_id: String) -> void:
		state.select_artifact(exhibit_id, state.media_id, ""))
	globe.claim_chosen.connect(func(claim_id: String) -> void: state.select_claim(claim_id))
	globe.status_changed.connect(func(text: String) -> void: _status(text))

	museum.status_changed.connect(_status)
	museum.lab_requested.connect(func() -> void: _go_route(ROUTE_LAB))
	museum.back_requested.connect(func() -> void: _go_route(ROUTE_GLOBE))
	museum.simulate_requested.connect(func(preset_id: String) -> void:
		_go_route(ROUTE_LAB)
		lab.apply_preset(preset_id))

	lab.status_changed.connect(_status)
	lab.route_requested.connect(func(route_id: String) -> void: _go_route(route_id))

	guide.status_changed.connect(_status)
	guide.visibility_changed.connect(_on_guide_visibility)
	guide.route_requested.connect(_apply_tour_step)
	guide.action_requested.connect(_apply_guide_action)
	_guide_panel.open_source.connect(_on_open_source)
	_palette.chosen.connect(_on_palette_chosen)

	_pack_manager.active_packs_changed.connect(func(ids: Array) -> void: _reload_content(ids))
	_pack_manager.reload_requested.connect(func() -> void: _reload_content(db.active_pack_ids.duplicate()))
	_pack_manager.import_requested.connect(_import_pack)
	_pack_manager.remove_requested.connect(_remove_pack)
	_pack_manager.close_requested.connect(func() -> void: _pack_manager.close())

	state.changed.connect(_save_state)


func _status(text: String) -> void:
	_shell_status.text = text


func _import_pack(path: String) -> void:
	var result := db.import_pack(path)
	if bool(result.get("ok", false)):
		_reload_content([])
		_pack_manager.refresh()
		_status("Imported %s." % str(result.get("pack_id", "")))
	else:
		_status("Import refused: %s" % str(result.get("message", "")))


func _remove_pack(pack_id: String) -> void:
	var result := db.remove_user_pack(pack_id)
	if bool(result.get("ok", false)):
		_reload_content([])
		_pack_manager.refresh()
		_status("Removed %s." % pack_id)
	else:
		_status("Could not remove %s: %s" % [pack_id, str(result.get("message", ""))])


# --- settings ----------------------------------------------------------------

func _apply_settings() -> void:
	var stored_quality := str(settings.get("quality", "cinematic"))
	var method := str(ProjectSettings.get_setting("rendering/renderer/rendering_method", "forward_plus"))
	if method == "gl_compatibility":
		stored_quality = "compatibility"
	quality_preset = QualityProfile.from_id(stored_quality)
	quality = QualityProfile.apply(quality_preset, get_viewport(), globe_view)
	globe_view.set_atmosphere_enabled(quality_preset != QualityProfile.Preset.COMPATIBILITY)
	_quality_select.select(quality_preset)

	reduced_motion = bool(settings.get("reduced_motion", false))
	_apply_reduced_motion(reduced_motion)

	var context: Variant = settings.get("context", {})
	if context is Dictionary and not (context as Dictionary).is_empty():
		state.from_dict(context)
		_restored = true
	var layout: Variant = settings.get("layout", {})
	if layout is Dictionary:
		state.set_layout(layout)
	if globe.view != null:
		# Restoring a saved layout is not a user action, so it says nothing.
		globe.set_simulation_overlay(bool(state.layout.get("sim_overlay", false)), false)
	_high_contrast = state.is_high_contrast()
	if _high_contrast:
		_root.theme = AppTheme.build()
		AppTheme.high_contrast(_root.theme)
	if state.exhibit_id.is_empty() and not db.exhibit_ids().is_empty():
		# Start on an exhibit that has an object to look at, so the gallery is
		# never an empty room on the first run.
		state.select_artifact(_default_exhibit(), state.media_id, state.hotspot_id)
	elif state.claim_id.is_empty() and not db.exhibit_ids().is_empty():
		state.select_artifact(state.exhibit_id if not state.exhibit_id.is_empty() else _default_exhibit(),
			state.media_id, state.hotspot_id)
	_timeline.set_year(state.year, true)
	globe.refresh()
	globe.set_exhibit(state.exhibit_id)
	_timeline.set_year(state.year, true)


## The first exhibit that has cleared media, or the first exhibit at all.
func _default_exhibit() -> String:
	for exhibit_id in db.exhibit_ids():
		if not (db.get_exhibit(str(exhibit_id)).get("media", []) as Array).is_empty():
			return str(exhibit_id)
	return str(db.exhibit_ids()[0]) if not db.exhibit_ids().is_empty() else ""


func _apply_reduced_motion(enabled: bool) -> void:
	reduced_motion = enabled
	museum.set_reduced_motion(enabled)
	guide.set_reduced_motion(enabled)
	if guide.tour != null:
		guide.tour.playing = false if enabled else guide.tour.playing


# --- routes ------------------------------------------------------------------

func _enter_atlas() -> void:
	_boot.visible = false
	if _restored and not state.exhibit_id.is_empty():
		_go_route(ROUTE_GLOBE)
		globe_view.restore_view(state.camera)
		_status("Welcome back. Your exhibit, pack and year were restored.")
	else:
		_go_route(ROUTE_GLOBE)
		_status("Drag to orbit. Wheel to zoom. Pick a marker or search for a place.")


func _sync_router() -> void:
	router.context.exhibit_id = state.exhibit_id
	router.context.selected_claim_id = state.claim_id
	router.context.active_media_id = state.media_id
	router.context.active_hotspot_id = state.hotspot_id
	router.context.timeline_year = state.year
	router.context.filter_region = state.filter_region
	router.context.filter_topic = state.filter_topic
	router.context.return_view = state.camera.duplicate(true)
	router.context.return_route = router.current_route


func _go_route(route_id: String, patch := {}) -> void:
	if route_id == ROUTE_MUSEUM and state.exhibit_id.is_empty() and not db.exhibit_ids().is_empty():
		state.select_artifact(str(db.exhibit_ids()[0]), state.media_id, state.hotspot_id)
	_sync_router()
	router.go(route_id, patch)
	_save_state()


func _on_route_changed(route_id: String, _context: ExhibitContext) -> void:
	var on_globe := route_id == ROUTE_GLOBE or route_id == ROUTE_BOOT
	globe_view.visible = on_globe or route_id == ROUTE_LAB
	globe_view.camera.current = on_globe or route_id == ROUTE_LAB
	museum_view.visible = route_id == ROUTE_MUSEUM
	museum_view.set_camera_active(route_id == ROUTE_MUSEUM)
	globe.set_hud_visible(route_id == ROUTE_GLOBE)
	globe.set_claims_visible(route_id == ROUTE_GLOBE and not _guide_panel.visible)
	_timeline_holder.visible = route_id == ROUTE_GLOBE
	_museum_panel.visible = route_id == ROUTE_MUSEUM
	_lab_panel.visible = route_id == ROUTE_LAB
	_top_bar.visible = route_id != ROUTE_BOOT
	# The globe has its own status line; the shell line is for the other routes.
	_shell_status.visible = route_id != ROUTE_GLOBE
	state.set_mode(_mode_for(route_id))
	for key in _route_buttons.keys():
		var button: Button = _route_buttons[key]
		button.set_pressed_no_signal(str(key) == route_id)
	if route_id == ROUTE_MUSEUM:
		museum.prepare(state.exhibit_id)
		if not state.hotspot_id.is_empty():
			museum.select_hotspot(state.hotspot_id)
	if route_id == ROUTE_LAB:
		_lab_panel.set_status("Choose a model, set the seed and press Run.")
	_save_state()


func _mode_for(route_id: String) -> String:
	match route_id:
		ROUTE_MUSEUM:
			return AppState.MODE_MUSEUM
		ROUTE_LAB:
			return AppState.MODE_LAB
	return AppState.MODE_GLOBE


func _apply_tour_step(route_id: String, patch: Dictionary) -> void:
	if patch.has("exhibit_id"):
		state.select_artifact(str(patch["exhibit_id"]), str(patch.get("active_media_id", state.media_id)),
			str(patch.get("active_hotspot_id", "")))
	if patch.has("selected_claim_id"):
		state.select_claim(str(patch["selected_claim_id"]))
	if patch.has("active_media_id") or patch.has("active_hotspot_id"):
		state.select_artifact(state.exhibit_id, str(patch.get("active_media_id", state.media_id)),
			str(patch.get("active_hotspot_id", state.hotspot_id)))
	if patch.has("timeline_year"):
		state.set_year(int(patch["timeline_year"]))
		_timeline.set_year(state.year, true)
	if route_id == ROUTE_MUSEUM:
		museum.prepare(state.exhibit_id)
		if not state.hotspot_id.is_empty():
			museum.select_hotspot(state.hotspot_id)
	_go_route(route_id, patch)
	if route_id == ROUTE_GLOBE and patch.has("fly_to"):
		var fly: Dictionary = patch["fly_to"]
		globe_view.fly_to(float(fly.get("lat", 0.0)), float(fly.get("lon", 0.0)), float(fly.get("distance", 34.0)), 1.4)


## Actions the guide asked for, after ToolProtocol checked them against the
## packs. Nothing reaches this function unchecked.
func _apply_guide_action(action: Dictionary) -> void:
	match str(action.get("kind", "")):
		"route":
			_apply_tour_step(str(action.get("route", ROUTE_GLOBE)), action.get("patch", {}))
		"year":
			state.set_year(int(action.get("year", state.year)))
			_timeline.set_year(state.year, true)
			_go_route(ROUTE_GLOBE)
		"window":
			state.set_window(int(action.get("start", state.window_start)), int(action.get("end", state.window_end)))
			_timeline.set_window(state.window_start, state.window_end)
			globe.refresh()
		"lab_preset":
			_go_route(ROUTE_LAB)
			lab.apply_preset(str(action.get("preset_id", "")))
		"compare":
			state.select_artifact(str(action.get("a", "")), str(state.media_id), "")
			_go_route(ROUTE_MUSEUM)
			museum.compare_with(str(action.get("b", "")))
		"map_mode":
			_go_route(ROUTE_GLOBE)
			var want_map := str(action.get("mode", "globe")) == "map"
			if globe.map_mode() != want_map:
				globe.toggle_map()


func _on_palette_chosen(kind: String, id: String, payload: Dictionary) -> void:
	match kind:
		"place":
			var place := db.get_place(id)
			state.select_place(id)
			_go_route(ROUTE_GLOBE)
			globe.show_place(id)
			globe_view.fly_to(float(place.get("lat", 0.0)), float(place.get("lon", 0.0)), 20.0, 1.0)
		"exhibit":
			state.select_artifact(id, "", "")
			_go_route(ROUTE_MUSEUM)
			museum.prepare(id)
		"media":
			var exhibit_id := str(payload.get("exhibit_id", ""))
			state.select_artifact(exhibit_id, id, "")
			_go_route(ROUTE_MUSEUM)
			museum.prepare(exhibit_id)
		"route":
			_go_route(ROUTE_GLOBE)
			globe.show_route(id)
		"preset":
			_go_route(ROUTE_LAB)
			lab.apply_preset(id)
		"command":
			_run_command(id)


func _run_command(id: String) -> void:
	match id:
		"globe":
			_go_route(ROUTE_GLOBE)
		"map":
			_go_route(ROUTE_GLOBE)
			if not globe.map_mode():
				globe.toggle_map()
		"museum":
			_go_route(ROUTE_MUSEUM)
		"lab":
			_go_route(ROUTE_LAB)
		"guide":
			guide.set_visible(true)
		"packs":
			_pack_manager.open()
		"tour":
			guide.tour_action("start")
		"contrast":
			_toggle_high_contrast()
		"diagnostics":
			_toggle_diagnostics()
		"sim_overlay":
			_go_route(ROUTE_GLOBE)
			globe.toggle_simulation_overlay()


## A click on a citation chip or an offline result. Three forms are accepted:
## a source id, "retriever:KIND:ID", and "exhibit:ID" from the guide panel.
func _on_open_source(reference: String) -> void:
	if reference.begins_with("retriever:"):
		var parts := reference.split(":")
		if parts.size() >= 3:
			var kind := parts[1]
			var record_id := ":".join(parts.slice(2))
			_on_palette_chosen(kind, record_id, {"exhibit_id": state.exhibit_id})
		return
	if db.get_source(reference).is_empty():
		_status("No source record with id %s." % reference)
		return
	_go_route(ROUTE_MUSEUM)
	museum.select_claim(reference)


func _toggle_high_contrast() -> void:
	_high_contrast = not _high_contrast
	_root.theme = AppTheme.build()
	if _high_contrast:
		AppTheme.high_contrast(_root.theme)
	state.set_layout({"high_contrast": _high_contrast})
	_status("High contrast %s." % ("on" if _high_contrast else "off"))


func _on_guide_visibility(visible: bool) -> void:
	_guide_button.set_pressed_no_signal(visible)
	globe.set_claims_visible(router.current_route == ROUTE_GLOBE and not visible)


# --- quality and diagnostics -------------------------------------------------

func _on_quality_selected(index: int) -> void:
	quality_preset = index
	quality = QualityProfile.apply(quality_preset, get_viewport(), globe_view)
	globe_view.set_atmosphere_enabled(quality_preset != QualityProfile.Preset.COMPATIBILITY)
	settings["quality"] = QualityProfile.id_of(quality_preset)
	_save_settings()
	var method := str(ProjectSettings.get_setting("rendering/renderer/rendering_method", "forward_plus"))
	if quality_preset == QualityProfile.Preset.COMPATIBILITY and method != "gl_compatibility":
		_status("Compatibility settings applied (render scale 0.75, no MSAA/TAA, atmosphere off). For the Compatibility renderer, relaunch with --rendering-method gl_compatibility; tools/launch.sh does it for you.")
	else:
		_status("%s: render scale %.2f, MSAA %s." % [
			str(quality.get("name", "")), float(quality.get("render_scale", 1.0)), str(quality.get("msaa", "off"))])


func _toggle_diagnostics() -> void:
	_diag_label.visible = not _diag_label.visible


# --- persistence -------------------------------------------------------------

func _save_state() -> void:
	settings["context"] = state.to_dict()
	settings["active_packs"] = db.active_pack_ids.duplicate()
	settings["layout"] = state.layout.duplicate(true)
	call_deferred("save_now")


func _save_settings() -> void:
	Persistence.save_settings(settings)


func save_now(force := false) -> void:
	if not is_inside_tree():
		return
	var now := Time.get_ticks_msec()
	if not force and _last_save_ms > 0 and now - _last_save_ms < 800:
		return
	_last_save_ms = now
	settings["quality"] = QualityProfile.id_of(quality_preset)
	settings["reduced_motion"] = reduced_motion
	settings["context"] = state.to_dict()
	settings["active_packs"] = db.active_pack_ids.duplicate()
	settings["layout"] = state.layout.duplicate(true)
	Persistence.save_settings(settings)
	Persistence.save_state({
		"context": state.to_dict(),
		"route": router.current_route,
	})


func _notification(what: int) -> void:
	if what == NOTIFICATION_WM_CLOSE_REQUEST or what == NOTIFICATION_PREDELETE:
		# The last change must reach the disk even when it came inside the
		# throttle window.
		save_now(true)


# --- input -------------------------------------------------------------------

func _unhandled_input(event: InputEvent) -> void:
	if not (event is InputEventKey) or not event.pressed or event.echo:
		return
	var key := (event as InputEventKey).keycode
	var ctrl := bool((event as InputEventKey).ctrl_pressed)
	if key == KEY_G:
		guide.toggle()
		return
	if key == KEY_F3:
		_toggle_diagnostics()
		return
	if ctrl and key == KEY_K:
		_palette.toggle()
		return
	if key == KEY_ESCAPE:
		if _palette.visible:
			_palette.close()
		elif _pack_manager.visible:
			_pack_manager.close()
		elif _guide_panel.visible:
			guide.set_visible(false)
		elif router.current_route != ROUTE_GLOBE:
			_go_route(ROUTE_GLOBE)
		return
	if key == KEY_SPACE and router.current_route == ROUTE_GLOBE:
		_timeline.toggle_play()
		return
	if key == KEY_R and router.current_route == ROUTE_GLOBE:
		globe_view.reset_view()
		return
	if key == KEY_O and router.current_route == ROUTE_GLOBE:
		globe.toggle_simulation_overlay()
		return
	if router.current_route == ROUTE_MUSEUM and not ctrl and key in [KEY_1, KEY_2, KEY_3, KEY_4, KEY_5]:
		var media := museum.current_media()
		var hotspots: Array = media.get("hotspots", [])
		var index := key - KEY_1
		if index >= 0 and index < hotspots.size():
			museum.select_hotspot(str((hotspots[index] as Dictionary).get("id", "")))


func _process(delta: float) -> void:
	diag.record_frame(delta)
	if _diag_label.visible:
		_diag_label.text = diag.summary(quality)
	if not _shot_path.is_empty():
		_shot_frames += 1
		if _shot_frames == 90:
			_capture_shot()


# --- screenshots -------------------------------------------------------------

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
	# A capture must not depend on the saved layout of whoever runs it.
	globe.set_simulation_overlay(false, false)
	DisplayServer.window_set_vsync_mode(DisplayServer.VSYNC_DISABLED)
	var exhibit_id := state.exhibit_id
	if exhibit_id.is_empty() or (db.get_exhibit(exhibit_id).get("media", []) as Array).is_empty():
		exhibit_id = _default_exhibit()
		state.select_artifact(exhibit_id, "", "")
	match _shot_view:
		"museum":
			var media_list: Array = db.get_exhibit(exhibit_id).get("media", [])
			var hotspots: Array = (media_list[0] as Dictionary).get("hotspots", []) if not media_list.is_empty() else []
			var hotspot_id := str((hotspots[1] as Dictionary).get("id", "")) if hotspots.size() > 1 else ""
			state.select_artifact(exhibit_id, str((media_list[0] as Dictionary).get("id", "")) if not media_list.is_empty() else "", hotspot_id)
			_go_route(ROUTE_MUSEUM)
			if not hotspot_id.is_empty():
				museum.select_hotspot(hotspot_id)
			var claim_ids: Array = (db.get_exhibit(exhibit_id).get("claims", []) as Array)
			if not claim_ids.is_empty():
				var claim_id := str((claim_ids[1] as Dictionary).get("id", "")) if claim_ids.size() > 1 else str((claim_ids[0] as Dictionary).get("id", ""))
				state.select_claim(claim_id)
				museum.select_claim(claim_id)
		"lab":
			_go_route(ROUTE_LAB)
			var result := IteratedLearning.run(IteratedLearning.default_params(), 7, 40)
			_lab_panel.show_result(result)
			_lab_panel.show_baseline(IteratedLearning.baseline(7, 40))
		"guide":
			guide.set_visible(true)
			_guide_panel.show_error("connection refused by 127.0.0.1:1234 (no model server was started)")
			_guide_panel.set_status("No model server connected. The tour, the exhibit and the lab still work.", true)
			_guide_panel.set_play_state(true)
			var steps: Array = db.get_exhibit(exhibit_id).get("tour", {}).get("steps", [])
			if steps.size() > 1:
				_guide_panel.show_tour_step(1, steps[1], steps.size())
		"palette":
			_palette.open()
		"overlay":
			globe_view.fly_to(0.0, 170.0, 30.0, 0.0)
			globe.set_simulation_overlay(true, false)
		"gallery":
			_go_route(ROUTE_MUSEUM)
		"map":
			globe.toggle_map()
			state.set_year(-3200)
			_timeline.set_year(-3200, true)
			globe.refresh()
		_:
			globe_view.fly_to(6.0, 168.0, 34.0, 0.0)
			state.set_year(-3200)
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
