class_name AppTheme
extends RefCounted

## One dark palette for the whole app: a museum after hours, not a dashboard.

const BG := Color(0.043, 0.055, 0.071)
const PANEL := Color(0.075, 0.090, 0.118, 0.97)
const PANEL_SOFT := Color(0.098, 0.118, 0.150, 0.96)
const INK := Color(0.905, 0.933, 0.965)
const MUTED := Color(0.612, 0.678, 0.760)
const ACCENT := Color(0.980, 0.780, 0.350)
const BLUE := Color(0.450, 0.720, 0.980)
const GREEN := Color(0.470, 0.850, 0.650)
const VIOLET := Color(0.780, 0.550, 0.950)
const DANGER := Color(0.980, 0.470, 0.420)

const TYPE_COLORS := {
	"documented_object": Color(0.980, 0.780, 0.350),
	"observation": Color(0.950, 0.860, 0.550),
	"reconstruction": Color(0.780, 0.550, 0.950),
	"scholarly_interpretation": Color(0.450, 0.720, 0.980),
	"model": Color(0.900, 0.500, 0.760),
}

const TYPE_LABELS := {
	"documented_object": "Documented object",
	"observation": "Observation",
	"reconstruction": "Reconstruction",
	"scholarly_interpretation": "Scholarly interpretation",
	"model": "Model output",
}


static func type_label(claim_type: String) -> String:
	return str(TYPE_LABELS.get(claim_type, claim_type.replace("_", " ").capitalize()))


static func type_color(claim_type: String) -> Color:
	return TYPE_COLORS.get(claim_type, MUTED)


static func build(high_contrast := false) -> Theme:
	var theme := Theme.new()
	theme.default_font_size = 16 if high_contrast else 14

	var panel_box := StyleBoxFlat.new()
	panel_box.bg_color = PANEL
	panel_box.border_color = Color(0.22, 0.27, 0.35, 0.9)
	panel_box.set_border_width_all(1)
	panel_box.set_corner_radius_all(10)
	panel_box.set_content_margin_all(14)
	panel_box.shadow_color = Color(0.0, 0.0, 0.0, 0.45)
	panel_box.shadow_size = 12
	theme.set_stylebox("panel", "PanelContainer", panel_box)

	var index_box := StyleBoxFlat.new()
	index_box.bg_color = Color(0.055, 0.068, 0.090)
	index_box.border_color = Color(0.22, 0.27, 0.35, 0.9)
	index_box.set_border_width_all(1)
	index_box.set_corner_radius_all(6)
	index_box.set_content_margin_all(4)
	theme.set_stylebox("panel", "ItemList", index_box)
	theme.set_color("font_color", "ItemList", INK)
	theme.set_color("font_selected_color", "ItemList", BG)
	theme.set_color("guide_color", "ItemList", Color(1, 1, 1, 0.06))
	var selected_box := StyleBoxFlat.new()
	selected_box.bg_color = ACCENT
	selected_box.set_corner_radius_all(4)
	theme.set_stylebox("selected", "ItemList", selected_box)
	theme.set_stylebox("selected_focus", "ItemList", selected_box)
	theme.set_stylebox("cursor", "ItemList", selected_box)

	var button_normal := StyleBoxFlat.new()
	button_normal.bg_color = Color(0.135, 0.165, 0.215)
	button_normal.set_corner_radius_all(7)
	button_normal.set_content_margin_all(8)
	button_normal.content_margin_left = 14
	button_normal.content_margin_right = 14

	var button_hover := button_normal.duplicate() as StyleBoxFlat
	button_hover.bg_color = Color(0.190, 0.235, 0.300)

	var button_pressed := button_normal.duplicate() as StyleBoxFlat
	button_pressed.bg_color = Color(0.250, 0.300, 0.375)

	var button_focus := button_normal.duplicate() as StyleBoxFlat
	button_focus.bg_color = Color(0.150, 0.185, 0.240)
	button_focus.border_color = ACCENT
	button_focus.set_border_width_all(1)

	theme.set_stylebox("normal", "Button", button_normal)
	theme.set_stylebox("hover", "Button", button_hover)
	theme.set_stylebox("pressed", "Button", button_pressed)
	theme.set_stylebox("focus", "Button", button_focus)
	theme.set_color("font_color", "Button", INK)
	theme.set_color("font_hover_color", "Button", Color(1, 1, 1))
	theme.set_color("font_focus_color", "Button", ACCENT)

	var line_edit := StyleBoxFlat.new()
	line_edit.bg_color = Color(0.055, 0.068, 0.088)
	line_edit.set_corner_radius_all(7)
	line_edit.set_border_width_all(1)
	line_edit.border_color = Color(0.24, 0.29, 0.37)
	line_edit.set_content_margin_all(8)
	theme.set_stylebox("normal", "LineEdit", line_edit)
	theme.set_stylebox("focus", "LineEdit", line_edit)
	theme.set_color("font_color", "LineEdit", INK)
	theme.set_color("font_placeholder_color", "LineEdit", Color(0.55, 0.6, 0.68))

	theme.set_color("font_color", "Label", INK)
	theme.set_color("font_color", "RichTextLabel", INK)
	theme.set_color("default_color", "RichTextLabel", INK)

	var list_box := StyleBoxFlat.new()
	list_box.bg_color = Color(0.055, 0.068, 0.088)
	list_box.set_corner_radius_all(7)
	list_box.set_content_margin_all(6)
	theme.set_stylebox("panel", "ItemList", list_box)
	theme.set_color("font_color", "ItemList", INK)
	theme.set_color("font_selected_color", "ItemList", Color(0.06, 0.07, 0.09))

	var selected := StyleBoxFlat.new()
	selected.bg_color = ACCENT
	selected.set_corner_radius_all(5)
	theme.set_stylebox("selected", "ItemList", selected)
	theme.set_stylebox("selected_focus", "ItemList", selected)

	theme.set_color("font_color", "CheckButton", INK)
	theme.set_color("font_color", "OptionButton", INK)
	return theme


static func heading(text: String, size := 16) -> Label:
	var label := Label.new()
	label.text = text
	label.add_theme_font_size_override("font_size", size)
	label.add_theme_color_override("font_color", INK)
	return label


static func caption(text: String) -> Label:
	var label := Label.new()
	label.text = text
	label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	label.add_theme_font_size_override("font_size", 12)
	label.add_theme_color_override("font_color", MUTED)
	return label


static func badge(text: String, colour: Color) -> Label:
	var label := Label.new()
	label.text = " " + text + " "
	label.add_theme_font_size_override("font_size", 11)
	label.add_theme_color_override("font_color", Color(0.05, 0.06, 0.08))
	var box := StyleBoxFlat.new()
	box.bg_color = colour
	box.set_corner_radius_all(4)
	box.set_content_margin_all(2)
	box.content_margin_left = 6
	box.content_margin_right = 6
	label.add_theme_stylebox_override("normal", box)
	label.size_flags_horizontal = Control.SIZE_SHRINK_BEGIN
	return label


static func divider() -> HSeparator:
	var separator := HSeparator.new()
	separator.add_theme_constant_override("separation", 10)
	return separator


## The accessibility variant: near-black panels, bright borders, larger type and
## a thick focus ring on every focusable control.
static func high_contrast(theme: Theme) -> Theme:
	theme.default_font_size = 17
	var panel := StyleBoxFlat.new()
	panel.bg_color = Color(0.0, 0.0, 0.0, 0.98)
	panel.border_color = Color(1.0, 1.0, 1.0, 0.85)
	panel.set_border_width_all(2)
	panel.set_corner_radius_all(6)
	panel.set_content_margin_all(16)
	theme.set_stylebox("panel", "PanelContainer", panel)
	var focus := StyleBoxFlat.new()
	focus.bg_color = Color(0.16, 0.18, 0.22, 0.98)
	focus.border_color = ACCENT
	focus.set_border_width_all(3)
	focus.set_corner_radius_all(6)
	for type in ["Button", "LineEdit", "OptionButton", "CheckButton", "ItemList"]:
		theme.set_stylebox("focus", type, focus)
	theme.set_color("font_color", "Label", Color(1.0, 1.0, 1.0))
	theme.set_color("font_color", "Button", Color(1.0, 1.0, 1.0))
	theme.set_color("font_color", "RichTextLabel", Color(0.95, 0.96, 0.98))
	return theme
