class_name MuseumPanel
extends Control

## The gallery's readable layer: provenance, rights, annotations and controls.
## The 3D object is in MuseumView; this panel is where the evidence is stated
## in words.

signal hotspot_selected(hotspot_id: String)
signal claim_selected(claim_id: String)
signal back_requested()
signal lab_requested()
signal reduced_motion_toggled(enabled: bool)
signal open_url(url: String)
signal image_selected(index: int)
signal compare_selected(exhibit_id: String)
signal scale_bar_toggled(enabled: bool)
signal simulate_requested(preset_id: String)

var media: Dictionary = {}
var exhibit: Dictionary = {}

var _title: Label
var _subtitle: Label
var _credit: Label
var _rights: Label
var _catalog: Label
var _source_button: Button
var _hotspot_buttons: VBoxContainer
var _annotation_title: Label
var _annotation_body: RichTextLabel
var _annotation_badge: Label
var _claim_list: ItemList
var _reduced_motion: CheckButton
var _gap_label: Label
var _carousel: HBoxContainer
var _image_caption: Label
var _provenance: RichTextLabel
var _simulate_preset := ""
var _compare_box: RichTextLabel
var _compare_select: OptionButton
var _scale_button: CheckButton
var _simulate_button: Button


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	_build()


func _build() -> void:
	var scroll := ScrollContainer.new()
	scroll.anchor_left = 0.0
	scroll.anchor_right = 0.0
	scroll.anchor_top = 0.0
	scroll.anchor_bottom = 1.0
	scroll.offset_left = 28.0
	scroll.offset_right = 470.0
	scroll.offset_top = 84.0
	scroll.offset_bottom = -24.0
	scroll.horizontal_scroll_mode = ScrollContainer.SCROLL_MODE_DISABLED
	add_child(scroll)

	var column := VBoxContainer.new()
	column.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	column.add_theme_constant_override("separation", 10)
	scroll.add_child(column)

	var card := PanelContainer.new()
	column.add_child(card)
	var card_column := VBoxContainer.new()
	card_column.add_theme_constant_override("separation", 6)
	card.add_child(card_column)

	card_column.add_child(AppTheme.badge("Documented object", AppTheme.ACCENT))
	_title = AppTheme.heading("Object", 19)
	_title.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	card_column.add_child(_title)
	_subtitle = AppTheme.caption("Photograph of a museum object, not a 3D scan.")
	card_column.add_child(_subtitle)
	_catalog = AppTheme.caption("")
	_catalog.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	card_column.add_child(_catalog)
	_credit = AppTheme.caption("")
	card_column.add_child(_credit)
	_rights = AppTheme.caption("")
	card_column.add_child(_rights)
	_source_button = Button.new()
	_source_button.text = "Open the source record"
	_source_button.focus_mode = Control.FOCUS_ALL
	_source_button.pressed.connect(func() -> void:
		if media.has("source_url"):
			open_url.emit(str(media["source_url"])))
	card_column.add_child(_source_button)

	var hotspots_card := PanelContainer.new()
	column.add_child(hotspots_card)
	var hotspots_column := VBoxContainer.new()
	hotspots_column.add_theme_constant_override("separation", 6)
	hotspots_card.add_child(hotspots_column)
	hotspots_column.add_child(AppTheme.heading("Look closer", 15))
	hotspots_column.add_child(AppTheme.caption("Three numbered points. Use the buttons or press 1, 2, 3."))
	_hotspot_buttons = VBoxContainer.new()
	_hotspot_buttons.add_theme_constant_override("separation", 4)
	hotspots_column.add_child(_hotspot_buttons)

	var annotation_card := PanelContainer.new()
	column.add_child(annotation_card)
	var annotation_column := VBoxContainer.new()
	annotation_column.add_theme_constant_override("separation", 6)
	annotation_card.add_child(annotation_column)
	_annotation_badge = AppTheme.badge("Documented object", AppTheme.ACCENT)
	annotation_column.add_child(_annotation_badge)
	_annotation_title = AppTheme.heading("", 15)
	annotation_column.add_child(_annotation_title)
	_annotation_body = RichTextLabel.new()
	_annotation_body.bbcode_enabled = true
	_annotation_body.fit_content = true
	_annotation_body.scroll_active = false
	_annotation_body.custom_minimum_size = Vector2(0, 60)
	annotation_column.add_child(_annotation_body)

	var claim_card := PanelContainer.new()
	column.add_child(claim_card)
	var claim_column := VBoxContainer.new()
	claim_column.add_theme_constant_override("separation", 6)
	claim_card.add_child(claim_column)
	claim_column.add_child(AppTheme.heading("Claims in this exhibit", 15))
	_claim_list = ItemList.new()
	_claim_list.custom_minimum_size = Vector2(0, 150)
	_claim_list.item_selected.connect(_on_claim_selected)
	claim_column.add_child(_claim_list)

	var gaps_card := PanelContainer.new()
	column.add_child(gaps_card)
	var gaps_column := VBoxContainer.new()
	gaps_card.add_child(gaps_column)
	gaps_column.add_child(AppTheme.heading("What this exhibit does not cover", 15))
	_gap_label = AppTheme.caption("")
	_gap_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	gaps_column.add_child(_gap_label)

	var image_card := PanelContainer.new()
	column.add_child(image_card)
	var image_column := VBoxContainer.new()
	image_column.add_theme_constant_override("separation", 6)
	image_card.add_child(image_column)
	image_column.add_child(AppTheme.heading("Images", 15))
	image_column.add_child(AppTheme.caption("Every view of the object that this pack ships. One image means one view, and the app says so rather than implying more."))
	_carousel = HBoxContainer.new()
	_carousel.add_theme_constant_override("separation", 6)
	image_column.add_child(_carousel)
	_image_caption = AppTheme.caption("")
	image_column.add_child(_image_caption)
	_scale_button = CheckButton.new()
	_scale_button.text = "Scale reference bar"
	_scale_button.tooltip_text = "A bar whose length is computed from the camera distance"
	_scale_button.toggled.connect(func(on: bool) -> void: scale_bar_toggled.emit(on))
	image_column.add_child(_scale_button)

	var provenance_card := PanelContainer.new()
	column.add_child(provenance_card)
	var provenance_column := VBoxContainer.new()
	provenance_column.add_theme_constant_override("separation", 6)
	provenance_card.add_child(provenance_column)
	provenance_column.add_child(AppTheme.heading("Provenance and citation", 15))
	_provenance = RichTextLabel.new()
	_provenance.bbcode_enabled = true
	_provenance.fit_content = true
	_provenance.scroll_active = false
	_provenance.custom_minimum_size = Vector2(0, 80)
	_provenance.text = "[color=#9cb0c6]No item-level record loaded.[/color]"
	provenance_column.add_child(_provenance)

	var compare_card := PanelContainer.new()
	column.add_child(compare_card)
	var compare_column := VBoxContainer.new()
	compare_column.add_theme_constant_override("separation", 6)
	compare_card.add_child(compare_column)
	compare_column.add_child(AppTheme.heading("Compare two exhibits", 15))
	_compare_select = OptionButton.new()
	_compare_select.add_item("Choose an exhibit to compare")
	_compare_select.item_selected.connect(func(index: int) -> void:
		if index > 0:
			compare_selected.emit(str(_compare_select.get_item_metadata(index))))
	compare_column.add_child(_compare_select)
	_compare_box = RichTextLabel.new()
	_compare_box.bbcode_enabled = true
	_compare_box.fit_content = true
	_compare_box.scroll_active = false
	_compare_box.custom_minimum_size = Vector2(0, 60)
	_compare_box.text = ""
	compare_column.add_child(_compare_box)

	var controls := PanelContainer.new()
	column.add_child(controls)
	var controls_column := VBoxContainer.new()
	controls_column.add_theme_constant_override("separation", 8)
	controls.add_child(controls_column)
	_reduced_motion = CheckButton.new()
	_reduced_motion.text = "Reduced motion"
	_reduced_motion.tooltip_text = "Stops the idle camera drift and the tour auto-advance."
	_reduced_motion.focus_mode = Control.FOCUS_ALL
	_reduced_motion.toggled.connect(func(on: bool) -> void: reduced_motion_toggled.emit(on))
	controls_column.add_child(_reduced_motion)
	var row := HBoxContainer.new()
	row.add_theme_constant_override("separation", 8)
	var back := Button.new()
	back.text = "Back to globe"
	back.pressed.connect(func() -> void: back_requested.emit())
	row.add_child(back)
	var lab := Button.new()
	lab.text = "Open the lab"
	lab.pressed.connect(func() -> void: lab_requested.emit())
	row.add_child(lab)
	controls_column.add_child(row)
	_simulate_button = Button.new()
	_simulate_button.text = "Simulate this exhibit"
	_simulate_button.tooltip_text = "Open the lab with this exhibit's preset"
	_simulate_button.disabled = true
	_simulate_button.pressed.connect(func() -> void: simulate_requested.emit(_simulate_preset))
	controls_column.add_child(_simulate_button)


func show_exhibit(new_exhibit: Dictionary) -> void:
	exhibit = new_exhibit
	var presets: Array = exhibit.get("lab_presets", [])
	_simulate_preset = str((presets[0] as Dictionary).get("id", "")) if not presets.is_empty() else ""
	if _simulate_button != null:
		_simulate_button.disabled = _simulate_preset.is_empty()
		_simulate_button.text = "Simulate this exhibit" if _simulate_preset.is_empty() else "Simulate: %s" % str((presets[0] as Dictionary).get("label", _simulate_preset))
	_claim_list.clear()
	for claim in exhibit.get("claims", []):
		var index := _claim_list.add_item("%s  ·  %s" % [
			AppTheme.type_label(str(claim.get("claim_type", ""))),
			str(claim.get("short_label", claim.get("id", ""))),
		])
		_claim_list.set_item_metadata(index, str(claim.get("id", "")))
		_claim_list.set_item_custom_fg_color(index, AppTheme.type_color(str(claim.get("claim_type", ""))))

	var gaps: Array = exhibit.get("gaps", [])
	var lines := PackedStringArray()
	for gap in gaps:
		lines.append("• " + str(gap.get("title", "")) + ": " + str(gap.get("text", "")))
	_gap_label.text = "\n\n".join(lines)


func show_media(new_media: Dictionary) -> void:
	media = new_media
	if media.is_empty():
		_title.text = "No media in this exhibit"
		_subtitle.text = "This exhibit has no cleared object or document to inspect."
		_catalog.text = ""
		_credit.text = ""
		_rights.text = ""
		_source_button.disabled = true
		return
	_title.text = str(media.get("title", "Object"))
	_subtitle.text = str(media.get("subtitle", "Photograph of a museum object, not a 3D scan."))
	_catalog.text = "Record: " + str(media.get("catalog_id", "not stated"))
	_credit.text = str(media.get("credit", ""))
	_rights.text = "Rights: " + str(media.get("rights", "not stated"))
	_source_button.disabled = str(media.get("source_url", "")).is_empty()

	for child in _hotspot_buttons.get_children():
		child.queue_free()
	for hotspot in media.get("hotspots", []):
		var button := Button.new()
		button.text = "%s  %s" % [str(hotspot.get("marker", "•")), str(hotspot.get("title", "Hotspot"))]
		button.alignment = HORIZONTAL_ALIGNMENT_LEFT
		button.focus_mode = Control.FOCUS_ALL
		var hotspot_id := str(hotspot.get("id", ""))
		button.pressed.connect(func() -> void: hotspot_selected.emit(hotspot_id))
		_hotspot_buttons.add_child(button)


func set_annotation(hotspot: Dictionary) -> void:
	if hotspot.is_empty():
		return
	_annotation_title.text = str(hotspot.get("title", ""))
	_annotation_body.text = str(hotspot.get("text", ""))
	_annotation_badge.text = " " + AppTheme.type_label(str(hotspot.get("claim_type", ""))) + " "
	_annotation_badge.add_theme_color_override("font_color", Color(0.05, 0.06, 0.08))
	var box := StyleBoxFlat.new()
	box.bg_color = AppTheme.type_color(str(hotspot.get("claim_type", "")))
	box.set_corner_radius_all(4)
	box.set_content_margin_all(2)
	box.content_margin_left = 6
	box.content_margin_right = 6
	_annotation_badge.add_theme_stylebox_override("normal", box)


func select_claim(claim_id: String, silent := false) -> void:
	for index in _claim_list.item_count:
		if str(_claim_list.get_item_metadata(index)) == claim_id:
			_claim_list.select(index)
			if not silent:
				_claim_list.ensure_current_is_visible()
			return


func set_reduced_motion_state(enabled: bool) -> void:
	_reduced_motion.set_pressed_no_signal(enabled)


## One button per shipped image. Selecting one asks the view to show that image.
func set_images(images: Array, selected := 0) -> void:
	if _carousel == null:
		return
	for child in _carousel.get_children():
		child.queue_free()
	if images.is_empty():
		_image_caption.text = "This exhibit ships no image."
		return
	for index in images.size():
		var entry: Dictionary = images[index]
		var button := Button.new()
		button.text = str(entry.get("label", "View %d" % (index + 1)))
		button.toggle_mode = true
		button.set_pressed_no_signal(index == selected)
		var captured := index
		button.pressed.connect(func() -> void: image_selected.emit(captured))
		_carousel.add_child(button)
	var current: Dictionary = images[clampi(selected, 0, images.size() - 1)]
	_image_caption.text = str(current.get("caption", ""))


## Item-level rights and the file's own record, from assets/provenance.json.
func show_provenance(entry: Dictionary) -> void:
	if _provenance == null:
		return
	if entry.is_empty():
		_provenance.text = "[color=#9cb0c6]No item-level record for this file in assets/provenance.json. That is a gap, not a clearance.[/color]"
		return
	var lines := PackedStringArray()
	lines.append("[b]%s[/b]" % str(entry.get("catalog_note", entry.get("id", ""))))
	# The date of the object and the date of the photograph are different facts.
	# The row names which one it shows instead of printing a bare date.
	var labels := {
		"artist": "Artist",
		"date_of_object": "Object date",
		"date_of_photograph": "Photograph date",
		"institution": "Institution",
		"license": "Licence",
		"license_url": "Licence URL",
		"reuse": "Reuse",
		"retrieved": "Retrieved",
	}
	for key in labels.keys():
		var value := str(entry.get(key, ""))
		if value.is_empty():
			continue
		lines.append("[color=#9cb0c6]%s:[/color] %s" % [str(labels[key]), value])
	if entry.has("page_url"):
		lines.append("[color=#9cb0c6]Record:[/color] [url=%s]%s[/url]" % [str(entry["page_url"]), str(entry["page_url"])])
	var shipped := str(entry.get("shipped_file", ""))
	if not shipped.is_empty():
		lines.append("[color=#9cb0c6]Shipped file:[/color] %s" % shipped)
	if entry.has("sha256"):
		var digest := str(entry["sha256"])
		var size_text := ""
		if entry.has("width") and entry.has("height"):
			size_text = " (%d × %d px)" % [int(entry["width"]), int(entry["height"])]
		lines.append("[color=#9cb0c6]SHA256 of the shipped file:[/color] %s%s" % [digest, size_text])
	if entry.has("raw_sha256"):
		lines.append("[color=#9cb0c6]SHA256 of the source download:[/color] %s" % str(entry["raw_sha256"]))
	_provenance.text = "\n".join(lines)


## Side-by-side facts. No judgement about which exhibit is better, only what
## each one states.
func show_compare(rows: Array, titles: Array) -> void:
	if _compare_box == null:
		return
	if rows.is_empty():
		_compare_box.text = ""
		return
	var lines := PackedStringArray()
	for row in rows:
		lines.append("[b]%s[/b]" % str((row as Dictionary).get("label", "")))
		var values: Array = (row as Dictionary).get("values", [])
		for index in values.size():
			var title := str(titles[index]) if index < titles.size() else "Exhibit %d" % (index + 1)
			lines.append("  [color=#9cb0c6]%s:[/color] %s" % [title, str(values[index])])
	_compare_box.text = "\n".join(lines)


func set_compare_options(entries: Array) -> void:
	if _compare_select == null:
		return
	_compare_select.clear()
	_compare_select.add_item("Choose an exhibit to compare")
	for entry in entries:
		_compare_select.add_item(str(entry.get("label", "")))
		_compare_select.set_item_metadata(_compare_select.item_count - 1, str(entry.get("id", "")))


func set_scale_bar_enabled(enabled: bool) -> void:
	if _scale_button != null:
		_scale_button.set_pressed_no_signal(enabled)


func _on_claim_selected(index: int) -> void:
	var claim_id := str(_claim_list.get_item_metadata(index))
	if not claim_id.is_empty():
		claim_selected.emit(claim_id)
