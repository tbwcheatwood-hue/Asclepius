class_name LabBaseline
extends RefCounted

## The fixed-parameter comparison run for a finished result.
##
## It runs on the same worker thread as the run itself, so the window never
## waits for a second simulation. The parameters are fixed per model, and the
## seed and generation count come from the run they compare with.

static func for_result(result: Dictionary) -> Dictionary:
	var model_id := str(result.get("model_id", ""))
	var seed_value := int(result.get("seed", 1))
	var generations := int(result.get("generations", 40))
	match model_id:
		IteratedLearning.MODEL_ID:
			return IteratedLearning.baseline(seed_value, generations)
		DiffusionModel.MODEL_ID:
			# No water barrier here: the comparison isolates the copy and
			# innovation rates, not the geography.
			return DiffusionModel.run({"nodes": 60, "neighbours": 4, "copy_rate": 1.0,
				"innovation": 0.0, "ocean_barrier": 0.0}, seed_value, generations)
		InnovationModel.MODEL_ID:
			return InnovationModel.run({"population": 200, "fidelity": 1.0, "innovation_rate": 0.02},
				seed_value, generations)
	return {}
