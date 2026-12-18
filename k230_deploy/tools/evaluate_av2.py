"""Compare geometric and learned near depth on separate Argoverse 2 val logs."""

import argparse
import json
import runpy
from collections import defaultdict
from pathlib import Path

import cv2

import evaluate_road
from av2_views import FOLDER, detection_rows
from evaluate_road import camera, distances
from road_data import LABELS, ROOT


def compare(candidate, size):
    estimates = defaultdict(list)
    scores = defaultdict(list)
    for row in json.loads((FOLDER / "val_observations.json").read_bytes()):
        cls = 0 if row["category"].endswith("BUS") else 3
        x1, y1, x2, y2 = row["box"]
        fx, fy = 100, 160
        w = fx*(x2-x1)/row["fx"]
        h = fy*(y2-y1)/row["fy"]
        if max(w, h) >= 318:
            continue
        box = [160-w/2, 160-h/2, 160+w/2, 160+h/2]
        estimates[cls].append([row["near"]] + predicted(cls, box, fx, fy))
    if candidate:
        for row, cls, found, fx, fy in detection_rows("val", candidate, expanded=True, size=size):
            if found:
                scores[cls].append([row["near"]] + predicted(cls, found[:4], fx, fy,
                                                             found[6] if len(found) > 6 else 1.0, size))
    result = {}
    for cls in sorted(set(estimates) | set(scores)):
        result[LABELS[cls]] = dict(ideal=distances(estimates[cls], cls) if estimates[cls] else {},
                                   matched=distances(scores[cls], cls) if scores[cls] else {})
    return result


def predicted(cls, box, fx, fy, factor=1.0, size=320):
    methods = [camera(fx, fy, trained, size) for trained in (False, True)]
    return [app.gap(cls, box, factor) for app in methods]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate")
    parser.add_argument("--size", type=int, choices=(320, 384), default=320)
    parser.add_argument("--coefficients", type=Path)
    parser.add_argument("--output", type=Path, default=ROOT / "reports/road_av2.json")
    args = parser.parse_args()
    if args.coefficients:
        evaluate_road.COEFFICIENTS = runpy.run_path(str(args.coefficients))["RANGE_COEFFICIENTS"]
    cv2.setNumThreads(1)
    report = compare(args.candidate, args.size)
    args.output.write_text(json.dumps(report, allow_nan=False, indent=2) + "\n", encoding="utf8")
    for cls, results in report.items():
        for kind, values in results.items():
            print(cls, kind, values.get("n"), values.get("mae"), values.get("bias"))
