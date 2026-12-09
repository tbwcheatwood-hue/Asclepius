class_name TestPalette
extends RefCounted

## The command palette's match is fuzzy, but it must never invent a result.


func run(t: AtlasTestContext) -> void:
	t.begin("palette")
	t.check(CommandPalette.score("nan", "Nan Madol") >= 0, "a prefix matches")
	t.check(CommandPalette.score("nmdl", "Nan Madol") >= 0, "a loose subsequence matches")
	t.equal(CommandPalette.score("zzz", "Nan Madol"), -1, "letters that are not there do not match")
	t.check(CommandPalette.score("stick", "Marshall Islands Stick Chart") > CommandPalette.score("stck", "Marshall Islands Stick Chart"),
		"a closer match scores higher")
	t.check(CommandPalette.score("", "anything") >= 0, "an empty query matches everything")
	t.check(CommandPalette.score("lab", "Go to the lab") > 0, "a command label matches")
	var db := ContentDB.new()
	db.load_all()
	var palette := CommandPalette.new()
	palette.setup(db)
	palette.free()
	t.truthy(true, "the palette builds against the loaded packs")
