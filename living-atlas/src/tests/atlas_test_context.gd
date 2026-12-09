class_name AtlasTestContext
extends RefCounted

## Minimal assertion context. No test framework dependency: the suite runs
## inside the engine with --headless --script.

var suite := ""
var checks := 0
var failures: Array[String] = []


func begin(name: String) -> void:
	suite = name
	print("\n== %s" % name)


func check(condition: bool, message: String) -> bool:
	checks += 1
	if not condition:
		failures.append("%s: %s" % [suite, message])
		print("  FAIL  ", message)
	return condition


func equal(actual: Variant, expected: Variant, message: String) -> bool:
	var same := str(actual) == str(expected)
	if actual is float or expected is float:
		same = absf(float(actual) - float(expected)) < 0.0001
	return check(same, "%s (got %s, expected %s)" % [message, str(actual), str(expected)])


func truthy(value: Variant, message: String) -> bool:
	return check(bool(value), message)


func falsy(value: Variant, message: String) -> bool:
	return check(not bool(value), message)


func contains(text: String, needle: String, message: String) -> bool:
	return check(text.contains(needle), "%s (missing '%s')" % [message, needle])


func lacks(text: String, needle: String, message: String) -> bool:
	return check(not text.contains(needle), "%s (unexpected '%s')" % [message, needle])
