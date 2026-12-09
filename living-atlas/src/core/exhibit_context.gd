class_name ExhibitContext
extends RefCounted

## The one object that carries a learner's place in the app.
##
## Every route (globe, museum, lab) reads and writes this. Nothing in the
## presentation layer stores its own copy, so a round trip cannot lose the
## selected claim, the date window or where the camera came from.

var exhibit_id := ""
var selected_claim_id := ""
var active_evidence_id := ""
var active_media_id := ""
var active_hotspot_id := ""
var tour_step := 0
var tour_id := ""
var timeline_year := 1200
var filter_region := "all"
var filter_topic := "all"
## Route to return to, and the camera view that route should restore.
var return_route := "globe"
var return_view := {}
## What the learner opened most recently, for the "back to the exhibit" path.
var museum_section := "object"


func to_dict() -> Dictionary:
	return {
		"exhibit_id": exhibit_id,
		"selected_claim_id": selected_claim_id,
		"active_evidence_id": active_evidence_id,
		"active_media_id": active_media_id,
		"active_hotspot_id": active_hotspot_id,
		"tour_step": tour_step,
		"tour_id": tour_id,
		"timeline_year": timeline_year,
		"filter_region": filter_region,
		"filter_topic": filter_topic,
		"return_route": return_route,
		"return_view": return_view.duplicate(true),
		"museum_section": museum_section,
	}


func from_dict(data: Dictionary) -> void:
	exhibit_id = str(data.get("exhibit_id", ""))
	selected_claim_id = str(data.get("selected_claim_id", ""))
	active_evidence_id = str(data.get("active_evidence_id", ""))
	active_media_id = str(data.get("active_media_id", ""))
	active_hotspot_id = str(data.get("active_hotspot_id", ""))
	tour_step = int(data.get("tour_step", 0))
	tour_id = str(data.get("tour_id", ""))
	timeline_year = int(data.get("timeline_year", 1200))
	filter_region = str(data.get("filter_region", "all"))
	filter_topic = str(data.get("filter_topic", "all"))
	return_route = str(data.get("return_route", "globe"))
	var view = data.get("return_view", {})
	return_view = view if view is Dictionary else {}
	museum_section = str(data.get("museum_section", "object"))


func duplicate_context() -> ExhibitContext:
	var copy := ExhibitContext.new()
	copy.from_dict(to_dict())
	return copy
