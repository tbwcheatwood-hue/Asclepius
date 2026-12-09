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

	# Monte Carlo: the summary of a seed sweep.
	var seed_list := MonteCarlo.seeds(4)
	t.equal(seed_list.size(), 4, "a sweep of four seeds has four entries")
	t.equal(seed_list[0], 1, "the sweep starts at seed 1")
	t.check(seed_list[3] > seed_list[0], "sweep seeds increase")

	var runs: Array = []
	for seed_value in [1, 2, 3]:
		runs.append(IteratedLearning.run(params, seed_value, 10))
	var summary := MonteCarlo.summarize(runs)
	t.equal(summary.size(), 11, "the summary has one row per generation")
	t.equal(int((summary[0] as Dictionary).get("seeds", 0)), 3, "every row counts the seeds that reached it")
	t.check(AtlasTestHelpers.all_in_range(MonteCarlo.mean_series(summary)), "mean series values stay inside 0..1")

	var identical := MonteCarlo.summarize([first, first])
	var reference_row: Dictionary = first["series"][5]
	t.check(absf(float((identical[5] as Dictionary)["expressivity_mean"]) - float(reference_row["expressivity"])) < 0.0001,
		"the mean of identical runs equals the run itself")
	t.check(absf(float((identical[5] as Dictionary)["expressivity_min"]) - float(reference_row["expressivity"])) < 0.0001,
		"a swept band collapses to one value when the seeds agree")

	# The comparison run travels with the result, computed off the main thread.
	var baseline := LabBaseline.for_result(first)
	t.equal(str(baseline.get("model_id", "")), IteratedLearning.MODEL_ID, "the baseline names the same model")
	t.equal(JSON.stringify(baseline.get("series", [])), JSON.stringify(IteratedLearning.baseline(7, 30).get("series", [])),
		"the baseline is the fixed-parameter run")
	var diffusion_baseline := LabBaseline.for_result(diffusion)
	t.equal(float(diffusion_baseline.get("params", {}).get("ocean_barrier", -1.0)), 0.0, "the diffusion baseline has no water barrier")
	t.equal(LabBaseline.for_result({"model_id": "nope"}).size(), 0, "an unknown model has no baseline")
	t.equal(IteratedLearning.metric_definitions().size(), 3, "each model defines its three metrics")
	t.contains(str(DiffusionModel.metric_definitions().get("expressivity", "")), "variant", "the diffusion definition names adoption")
	t.contains(str(InnovationModel.metric_definitions().get("structural_regularity", "")), "distinct", "the innovation definition names distinct elements")
	t.contains(LabCSV.to_json(first), "metric_definitions", "the JSON export carries the metric definitions")

	var network := DiffusionModel.build_network(40, 4, 1)
	var max_degree := 0
	for contacts in network:
		max_degree = maxi(max_degree, (contacts as Array).size())
	t.check(max_degree > 4, "the network has long links beyond the ring (max degree %d)" % max_degree)

	var described := MonteCarlo.describe(runs)
	t.equal(int(described.get("seeds", 0)), 3, "the description counts the runs")
	t.equal(str(described.get("model", "")), IteratedLearning.MODEL_ID, "the description names the model")
	t.check(float(described.get("worst_spread", 0.0)) >= 0.0, "the spread is never negative")
	t.equal(MonteCarlo.summarize([]).size(), 0, "an empty sweep summarises to nothing")
	t.equal(MonteCarlo.describe([]).size(), 0, "an empty sweep describes nothing")
