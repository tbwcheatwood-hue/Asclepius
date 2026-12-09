class_name PackManager
extends Control

## The pack manager: which packs are active, what each one says about itself,
## what failed validation, and the way to import or remove an imported pack.
##
## Toggling a pack only changes what this session indexes. Nothing is deleted
## and no file is rewritten except when the learner imports a new pack.

signal active_packs_changed(ids: Array)
signal reload_requested()
signal import_requested(path: String)
signal remove_requested(pack_id: String)
signal close_requested()

var db: ContentDB

var _rows: VBoxContainer
var _report: RichTextLabel
var _counts: Label
var _dialog: FileDialog


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_STOP
	visible = false
	_build()


func setup(content: ContentDB) -> void:
	db = content
	refresh()


func _build() -> void:
	var shade := ColorRect.new()
	shade.color = Color(0.01, 0.014, 0.02, 0.82)
	shade.set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	shade.mouse_filter = Control.MOUSE_FILTER_STOP
	add_child(shade)

	var card := PanelContainer.new()
	card.set_anchors_and_offsets_preset(Control.PRESET_CENTER)
	card.offset_left = -420
	card.offset_right = 420
	card.offset_top = -300
	card.offset_bottom = 300
	add_child(card)

	var column := VBoxContainer.new()
	column.add_theme_constant_override("separation", 10)
	card.add_child(column)

	var head := HBoxContainer.new()
	head.add_theme_constant_override("separation", 10)
	head.add_child(AppTheme.heading("Content packs", 20))
	var spacer := Control.new()
	spacer.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	head.add_child(spacer)
	var close := Button.new()
	close.text = "Close"
	close.pressed.connect(func() -> void: close_requested.emit())
	head.add_child(close)
	column.add_child(head)

	_counts = AppTheme.caption("")
	column.add_child(_counts)
	column.add_child(AppTheme.caption("A pack that fails validation is listed with its error. The atlas will not open while any loaded pack has an error."))

	var scroll := ScrollContainer.new()
	scroll.size_flags_vertical = Control.SIZE_EXPAND_FILL
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	column.add_child(scroll)
	_rows = VBoxContainer.new()
	_rows.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_rows.add_theme_constant_override("separation", 8)
	scroll.add_child(_rows)

	var buttons := HBoxContainer.new()
	buttons.add_theme_constant_override("separation", 8)
	var reload := Button.new()
	reload.text = "Reload packs"
	reload.tooltip_text = "Re-read res://content and user://packs"
	reload.pressed.connect(func() -> void: reload_requested.emit())
	buttons.add_child(reload)
	var import := Button.new()
	import.text = "Import a pack…"
	import.pressed.connect(func() -> void: _dialog.popup_centered_ratio(0.6))
	buttons.add_child(import)
	column.add_child(buttons)

	_report = RichTextLabel.new()
	_report.bbcode_enabled = true
	_report.fit_content = true
	_report.scroll_active = false
	_report.custom_minimum_size = Vector2(0, 90)
	column.add_child(_report)

	_dialog = FileDialog.new()
	_dialog.file_mode = FileDialog.FILE_MODE_OPEN_FILE
	_dialog.access = FileDialog.ACCESS_FILESYSTEM
	_dialog.filters = PackedStringArray(["*.json ; Exhibit pack"])
	_dialog.title = "Import an exhibit pack"
	_dialog.file_selected.connect(func(path: String) -> void: import_requested.emit(path))
	add_child(_dialog)


func open() -> void:
	refresh()
	visible = true


func close() -> void:
	visible = false


func refresh() -> void:
	if _rows == null or db == null:
		return
	for child in _rows.get_children():
		_rows.remove_child(child)
		child.queue_free()

	var metas := db.active_pack_meta()
	_counts.text = "%d pack(s) loaded from %d file(s); %d active." % [
		db.all_packs.size(), db.discover_paths.size(), db.active_pack_ids.size()]

	for pack in db.all_packs:
		var pack_id := str(pack.get("pack_id", ""))
		var meta := db.get_pack_meta(pack_id)
		var row := PanelContainer.new()
		_rows.add_child(row)
		var column := VBoxContainer.new()
		column.add_theme_constant_override("separation", 4)
		row.add_child(column)

		var head := HBoxContainer.new()
		head.add_theme_constant_override("separation", 8)
		var toggle := CheckBox.new()
		toggle.text = str(meta.get("title", pack_id))
		toggle.button_pressed = db.active_pack_ids.has(pack_id)
		toggle.focus_mode = Control.FOCUS_ALL
		toggle.toggled.connect(func(on: bool) -> void: _toggle(pack_id, on))
		head.add_child(toggle)
		var badge_text := "%s v%s" % [pack_id, str(meta.get("pack_version", "?"))]
		var badge := AppTheme.badge(badge_text, AppTheme.GREEN if bool(meta.get("ok", false)) else AppTheme.DANGER)
		head.add_child(badge)
		var origin := AppTheme.badge(str(meta.get("origin", "")) + " file", AppTheme.MUTED)
		head.add_child(origin)
		column.add_child(head)

		var facts := PackedStringArray()
		facts.append("schema %d" % int(meta.get("schema_version", 1)))
		if not str(meta.get("region", "")).is_empty():
			facts.append(str(meta.get("region", "")))
		var era: Dictionary = meta.get("era_range", {})
		if not era.is_empty():
			facts.append(AtlasMath.format_range(int(era.get("start", 0)), int(era.get("end", 0))))
		facts.append("%d exhibit(s)" % (meta.get("exhibit_ids", []) as Array).size())
		if not str(meta.get("license", "")).is_empty():
			facts.append(str(meta.get("license", "")))
		column.add_child(AppTheme.caption(" · ".join(facts)))

		var path_label := AppTheme.caption(str(meta.get("path", "")))
		path_label.add_theme_font_size_override("font_size", 10)
		column.add_child(path_label)

		for error in meta.get("warnings", []):
			var warning_label := AppTheme.caption("! " + str(error))
			warning_label.add_theme_color_override("font_color", AppTheme.ACCENT)
			column.add_child(warning_label)
		for error in meta.get("errors", []):
			var error_label := AppTheme.caption("✕ " + str(error))
			error_label.add_theme_color_override("font_color", AppTheme.DANGER)
			column.add_child(error_label)

		if str(meta.get("origin", "")) == "imported":
			var remove := Button.new()
			remove.text = "Remove this imported pack"
			remove.pressed.connect(func() -> void: remove_requested.emit(pack_id))
			column.add_child(remove)

	var lines := PackedStringArray()
	if db.report.get("errors", []).is_empty():
		lines.append("[color=#78d9a6]Validator: pass. %d warning(s).[/color]" % (db.report.get("warnings", []) as Array).size())
	else:
		lines.append("[color=#f0786b]Validator: %d error(s).[/color]" % (db.report.get("errors", []) as Array).size())
		for error in db.report.get("errors", []):
			lines.append("  - " + str(error))
	_report.text = "\n".join(lines)


func _toggle(pack_id: String, on: bool) -> void:
	var active: Array = db.active_pack_ids.duplicate()
	if on and not active.has(pack_id):
		active.append(pack_id)
	elif not on and active.has(pack_id):
		active.erase(pack_id)
	if active.is_empty():
		# Turning every pack off would leave an empty app; keep the last one on.
		active = [pack_id]
	active_packs_changed.emit(active)
