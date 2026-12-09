extends SceneTree

## Runs every suite. Usage:
##   godot --headless --path . --script res://src/tests/test_runner.gd
## Exit code 0 means every check passed.

const SUITES := [
	preload("res://src/tests/test_atlas_math.gd"),
	preload("res://src/tests/test_content.gd"),
	preload("res://src/tests/test_multipack.gd"),
	preload("res://src/tests/test_router.gd"),
	preload("res://src/tests/test_persistence.gd"),
	preload("res://src/tests/test_lab.gd"),
	preload("res://src/tests/test_guide.gd"),
	preload("res://src/tests/test_tour.gd"),
	preload("res://src/tests/test_cluster.gd"),
	preload("res://src/tests/test_globe.gd"),
	preload("res://src/tests/test_ocean.gd"),
	preload("res://src/tests/test_palette.gd"),
]


func _initialize() -> void:
	var context := AtlasTestContext.new()
	for suite_script in SUITES:
		var suite: RefCounted = suite_script.new()
		suite.run(context)

	print("\n----")
	print("checks: %d, failures: %d" % [context.checks, context.failures.size()])
	if context.failures.is_empty():
		print("RESULT: PASS")
		quit(0)
	else:
		for failure in context.failures:
			printerr("FAILED ", failure)
		print("RESULT: FAIL")
		quit(1)
