class_name SceneRouter
extends Node

## ID-based route table. No route is loaded by file path from a signal; the
## router owns the mapping so a content id can never be used as a scene path.

signal route_changed(route_id: String, context: ExhibitContext)
signal route_rejected(route_id: String, reason: String)

const ROUTE_BOOT := "boot"
const ROUTE_GLOBE := "globe"
const ROUTE_MUSEUM := "museum"
const ROUTE_LAB := "lab"

const ROUTES := [ROUTE_BOOT, ROUTE_GLOBE, ROUTE_MUSEUM, ROUTE_LAB]

var current_route := ROUTE_BOOT
var context := ExhibitContext.new()
var history: Array[String] = []


func go(route_id: String, patch := {}) -> bool:
	if not ROUTES.has(route_id):
		route_rejected.emit(route_id, "unknown route id")
		return false
	if route_id == current_route:
		_apply_patch(patch)
		route_changed.emit(route_id, context)
		return true
	if not history.is_empty() and history[-1] == current_route and route_id == current_route:
		history.pop_back()
	history.append(current_route)
	if history.size() > 32:
		history.pop_front()
	current_route = route_id
	_apply_patch(patch)
	route_changed.emit(route_id, context)
	return true


## Return to the previous route. The exhibit context is kept as it is.
func go_back() -> bool:
	if history.is_empty():
		return false
	var target: String = history.pop_back()
	current_route = target
	route_changed.emit(target, context)
	return true


func go_with_return(route_id: String, patch := {}) -> bool:
	if context.return_route.is_empty():
		context.return_route = current_route
	return go(route_id, patch)


func reset() -> void:
	current_route = ROUTE_BOOT
	context = ExhibitContext.new()
	history.clear()


func _apply_patch(patch: Variant) -> void:
	if not (patch is Dictionary):
		return
	for key in patch.keys():
		match str(key):
			"exhibit_id":
				context.exhibit_id = str(patch[key])
			"selected_claim_id":
				context.selected_claim_id = str(patch[key])
			"active_evidence_id":
				context.active_evidence_id = str(patch[key])
			"active_media_id":
				context.active_media_id = str(patch[key])
			"active_hotspot_id":
				context.active_hotspot_id = str(patch[key])
			"tour_step":
				context.tour_step = int(patch[key])
			"tour_id":
				context.tour_id = str(patch[key])
			"timeline_year":
				context.timeline_year = int(patch[key])
			"filter_region":
				context.filter_region = str(patch[key])
			"filter_topic":
				context.filter_topic = str(patch[key])
			"return_route":
				context.return_route = str(patch[key])
			"return_view":
				if patch[key] is Dictionary:
					context.return_view = (patch[key] as Dictionary).duplicate(true)
			"museum_section":
				context.museum_section = str(patch[key])
