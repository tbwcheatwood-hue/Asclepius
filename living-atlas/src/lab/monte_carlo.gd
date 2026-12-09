class_name MonteCarlo
extends RefCounted

## A parameter sweep over many seeds, summarised per generation.
##
## The summary is deliberately plain: for each generation it gives the mean,
## minimum and maximum of each metric across the seeds. That band shows the
## spread that a single run hides; it is not a confidence interval and the app
## does not label it as one.
##
## The sweep runs on the WorkerThreadPool (see MonteCarloRunner); this file is
## the pure part, so it can be tested without a scene tree.

const METRICS := ["expressivity", "transmission_accuracy", "structural_regularity"]


static func seeds(count: int, start := 1) -> Array:
	var list: Array = []
	for index in maxi(1, count):
		list.append(start + index)
	return list


## results: an Array of model results, each with a "series" Array.
static func summarize(results: Array) -> Array:
	var length := 0
	for result in results:
		length = maxi(length, (result.get("series", []) as Array).size())
	if length == 0:
		return []
	var summary: Array = []
	for generation in length:
		var row := {"generation": generation, "seeds": 0}
		for metric in METRICS:
			row[metric + "_mean"] = 0.0
			row[metric + "_min"] = 1.0
			row[metric + "_max"] = 0.0
		var count := 0
		for result in results:
			var series: Array = result.get("series", [])
			if generation >= series.size():
				continue
			var point: Dictionary = series[generation]
			count += 1
			for metric in METRICS:
				var value := float(point.get(metric, 0.0))
				row[metric + "_mean"] = float(row[metric + "_mean"]) + value
				row[metric + "_min"] = minf(float(row[metric + "_min"]), value)
				row[metric + "_max"] = maxf(float(row[metric + "_max"]), value)
		if count == 0:
			continue
		row["seeds"] = count
		for metric in METRICS:
			row[metric + "_mean"] = float(row[metric + "_mean"]) / float(count)
		summary.append(row)
	return summary


## Turns the summary into chart rows the metric graph can draw with the same
## keys it already uses for a single run.
static func mean_series(summary: Array) -> Array:
	var rows: Array = []
	for row in summary:
		var entry := {"generation": int(row.get("generation", 0))}
		for metric in METRICS:
			entry[metric] = float(row.get(metric + "_mean", 0.0))
		rows.append(entry)
	return rows


static func bound_series(summary: Array, key: String, upper: bool) -> Array:
	var rows: Array = []
	for row in summary:
		var entry := {"generation": int(row.get("generation", 0))}
		for metric in METRICS:
			entry[metric] = float(row.get(metric + ("_max" if upper else "_min"), 0.0))
		rows.append(entry)
	return rows


static func describe(results: Array) -> Dictionary:
	if results.is_empty():
		return {}
	var summary := summarize(results)
	if summary.is_empty():
		return {}
	var last: Dictionary = summary[summary.size() - 1]
	var spread := 0.0
	for metric in METRICS:
		spread = maxf(spread, float(last.get(metric + "_max", 0.0)) - float(last.get(metric + "_min", 0.0)))
	return {
		"seeds": results.size(),
		"generations": summary.size(),
		"final": last,
		"worst_spread": spread,
		"model": str((results[0] as Dictionary).get("model_id", "")),
		"version": str((results[0] as Dictionary).get("version", "")),
	}
