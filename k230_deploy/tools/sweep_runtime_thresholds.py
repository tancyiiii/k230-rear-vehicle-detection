"""Re-evaluate cached tracking or rear detections at person score thresholds."""

import argparse
import json
import runpy
from pathlib import Path

from evaluate_road import CODE, ROOT, actual_range


def summarize(cache_path, split, thresholds, coefficients_path, report_threshold=None):
    records = json.loads(cache_path.read_text(encoding="utf8"))
    coefficients = runpy.run_path(str(coefficients_path))["RANGE_COEFFICIENTS"]
    import evaluate_road

    evaluate_road.COEFFICIENTS = coefficients
    rows = []
    full_report = None
    for threshold in thresholds:
        filtered = []
        for sequence, stamp, fx, fy, truth, pair in records:
            baseline, candidate = pair
            candidate = [box for box in candidate
                         if box[5] != 6 or box[4] >= threshold]
            filtered.append((sequence, stamp, fx, fy, truth, [baseline, candidate]))
        result = actual_range(filtered, split, size=320)
        if report_threshold is not None and threshold == report_threshold:
            result["input_size"] = 320
            result["thresholds"] = {**CODE.ROAD_MIN_CONFIDENCE, 6: threshold}
            result["detectors"] = ["dual", "road_320"]
            result["range_methods"] = ["geometric", "trained"]
            full_report = result
        person = result["classes"].get("person", {})
        car = result["classes"].get("car", {})
        rows.append({
            "person_threshold": threshold,
            "person_detector": person.get("detector_metrics", [None, None])[1],
            "person_danger_total_and_confirmed": person.get("danger_total_and_confirmed"),
            "person_unmatched_danger": person.get("unmatched_danger"),
            "car_detector": car.get("detector_metrics", [None, None])[1],
            "car_near_face_mae": car.get("common", {}).get("mae"),
            "car_speed_mae": car.get("speed_mae"),
        })
    return ({"split": split, "frames": len(records), "cache": str(cache_path), "results": rows},
            full_report)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--split", choices=("tracking", "rear"), required=True)
    parser.add_argument("--thresholds", type=float, nargs="+",
                        default=[0.20, 0.225, 0.25, 0.275, 0.30, 0.325, 0.35, 0.40])
    parser.add_argument("--coefficients", type=Path, default=ROOT / "board/road_range.py")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report-threshold", type=float,
                        help="Also write the complete range report at this threshold")
    parser.add_argument("--report-output", type=Path)
    args = parser.parse_args()
    report, full_report = summarize(args.cache, args.split, args.thresholds,
                                    args.coefficients, args.report_threshold)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf8")
    if args.report_threshold is not None:
        if args.report_output is None or full_report is None:
            parser.error("--report-output and a matching --thresholds value are required")
        args.report_output.parent.mkdir(parents=True, exist_ok=True)
        args.report_output.write_text(json.dumps(full_report, indent=2, allow_nan=False) + "\n",
                                      encoding="utf8")
    for row in report["results"]:
        person = row["person_detector"] or {}
        print(args.split, row["person_threshold"],
              "person precision/recall", round(person.get("precision", 0), 3),
              round(person.get("recall", 0), 3),
              "unmatched danger", row["person_unmatched_danger"],
              "car MAE", row["car_near_face_mae"],
              "car speed MAE", row["car_speed_mae"], flush=True)
