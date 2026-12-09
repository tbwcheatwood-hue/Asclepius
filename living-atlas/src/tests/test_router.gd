class_name TestRouter
extends RefCounted

## Routing keeps the one exhibit context, including the return view.


func run(t: AtlasTestContext) -> void:
	t.begin("router")

	var router := SceneRouter.new()
	var seen: Array = []
	router.route_changed.connect(func(route_id: String, _ctx: ExhibitContext) -> void: seen.append(route_id))
	router.route_rejected.connect(func(_route_id: String, _reason: String) -> void: seen.append("rejected"))

	t.truthy(router.go("globe"), "going to the globe works")
	t.equal(router.current_route, "globe", "current route is the globe")
	t.truthy(not router.go("nowhere"), "an unknown route id is refused")
	t.truthy(seen.has("rejected"), "the refusal is reported")

	router.go("museum", {"exhibit_id": "ex_pacific_pulse", "selected_claim_id": "claim_object_gap"})
	t.equal(router.context.exhibit_id, "ex_pacific_pulse", "the exhibit id reaches the context")
	t.equal(router.context.selected_claim_id, "claim_object_gap", "the claim id reaches the context")

	router.go("lab", {"timeline_year": 1884})
	t.equal(router.context.selected_claim_id, "claim_object_gap", "moving to the lab keeps the selection")
	t.equal(router.context.timeline_year, 1884, "the lab sees the same year")

	router.context.active_hotspot_id = "hs_shells"
	router.context.return_view = {"lat": -17.8, "lon": 178.0, "distance": 15.0}
	t.truthy(router.go_back(), "back returns to the previous route")
	t.equal(router.current_route, "museum", "back goes to the museum")
	t.equal(router.context.active_hotspot_id, "hs_shells", "back keeps the hotspot")
	t.equal(router.context.return_view.get("lon", 0.0), 178.0, "the return view survives a round trip")

	var snapshot := router.context.to_dict()
	var copy := ExhibitContext.new()
	copy.from_dict(snapshot)
	t.equal(copy.to_dict(), snapshot, "the context serialises and restores without loss")
	copy.selected_claim_id = "other"
	t.equal(router.context.selected_claim_id, "claim_object_gap", "a restored copy does not alias the original")

	router.reset()
	t.equal(router.current_route, "boot", "reset returns to boot")
	t.equal(router.context.exhibit_id, "", "reset clears the context")
