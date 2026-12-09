class_name TestLab
extends RefCounted

## Reproducibility, metric bounds, empty and extreme inputs, cancellation.


func run(t: AtlasTestContext) -> void:
	t.begin("lab")

	var params := IteratedLearning.default_params()
	var first := IteratedLearning.run(params, 7, 30)
	var second := IteratedLearning.run(params, 7, 30)
	t.equal(JSON.stringify(first.get("series", [])), JSON.stringify(second.get("series", [])), "the same seed and parameters give the same series")
	var other := IteratedLearning.run(params, 8, 30)
	t.check(JSON.stringify(first.get("series", [])) != JSON.stringify(other.get("series", [])), "a different seed gives a different run")
	t.equal(first.get("version", ""), IteratedLearning.VERSION, "the result carries the model version")
	t.equal(first.get("params", {}).get("bottleneck", 0), 5, "the result carries the parameters")

	for row in first.get("series", []):
		for key in ["expressivity", "transmission_accuracy", "structural_regularity"]:
			var value := float(row.get(key, -1.0))
			if value < 0.0 or value > 1.0:
				t.check(false, "metric %s is inside 0..1 (got %f)" % [key, value])
	t.check(true, "all metrics are inside 0..1")

	t.equal(IteratedLearning.run(params, 7, 0).get("series", []).size(), 1, "zero generations still gives the starting state")

	var narrow := IteratedLearning.run({"bottleneck": 1, "copy_error": 0.6, "pressure": 1.0}, 3, 25)
	t.truthy(not bool(narrow.get("cancelled", true)), "bottleneck 1 with maximum error still runs")
	var wide := IteratedLearning.run({"bottleneck": 12, "copy_error": 0.0, "pressure": 0.0}, 3, 25)
	t.equal(wide.get("series", [])[-1].get("transmission_accuracy", 0.0), 1.0, "no copying error over the full set transmits exactly")
	t.check(float(wide.get("series", [])[-1].get("structural_regularity", 1.0)) < 0.6, "no regularity pressure leaves structure near chance")

	var regular := IteratedLearning.run({"bottleneck": 4, "copy_error": 0.05, "pressure": 1.0}, 11, 25)
	var start_regularity := float(regular.get("series", [])[0].get("structural_regularity", 1.0))
	var end_regularity := float(regular.get("series", [])[-1].get("structural_regularity", 0.0))
	t.check(end_regularity > start_regularity, "pressure raises regularity over generations (%.2f -> %.2f)" % [start_regularity, end_regularity])

	var cancelled := IteratedLearning.run(params, 7, 40, Callable(), func() -> bool: return true)
	t.truthy(bool(cancelled.get("cancelled", false)), "a cancelled run reports that it was cancelled")

	var csv := LabCSV.to_csv(first)
	t.contains(csv, "model,model_version,seed,parameters,generation", "the CSV header names model, version, seed and parameters")
	t.contains(csv, "iterated_learning,1.0.0,7,", "the CSV rows carry the model, version and seed")
	t.contains(csv, "bottleneck", "the CSV rows carry the parameters")
	var rows := csv.strip_edges().split("\n")
	t.equal(rows.size(), 32, "the CSV has a header and one row per generation")
	t.equal(csv, LabCSV.to_csv(second), "the same run exports the same CSV")

	var diffusion := DiffusionModel.run(DiffusionModel.default_params(), 5, 120)
	var diffusion_again := DiffusionModel.run(DiffusionModel.default_params(), 5, 120)
	t.equal(JSON.stringify(diffusion.get("series", [])), JSON.stringify(diffusion_again.get("series", [])), "the diffusion model is reproducible")
	t.check(float(diffusion.get("series", [])[-1].get("expressivity", 0.0)) > 0.0, "the diffusion model adopts at least one variant")

	var innovation := InnovationModel.run(InnovationModel.default_params(), 5, 80)
	var innovation_again := InnovationModel.run(InnovationModel.default_params(), 5, 80)
	t.equal(JSON.stringify(innovation.get("series", [])), JSON.stringify(innovation_again.get("series", [])), "the innovation model is reproducible")
	t.check(int(innovation.get("final_max_toolkit", 0)) > 0, "the innovation model keeps at least one element")

	var tiny := InnovationModel.run({"population": 2, "fidelity": 0.0, "innovation_rate": 0.0}, 1, 5)
	t.truthy(not bool(tiny.get("cancelled", true)), "the innovation model accepts the smallest population")
	t.check(AtlasTestHelpers.all_in_range(tiny.get("series", [])), "innovation metrics stay inside 0..1")
	t.check(AtlasTestHelpers.all_in_range(diffusion.get("series", [])), "diffusion metrics stay inside 0..1")
