"""Compare range formulas on the exact same road-model detections."""

import argparse
import hashlib
import json
import runpy
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from evaluate_road import CODE, distances, frame_boxes, match, model_pair
from road_data import LABELS, ROOT

TRAIN_RANGE_PATH = ROOT / "tmp/road_final/road_range_full_detected.py"
TRAIN_PARAMS_PATH = ROOT / "tmp/road_final/road_tune_11_depth_full.npz"
DEPLOY_RANGE_PATH = ROOT / "board/road_range.py"
TRAIN_COEFFICIENTS = runpy.run_path(str(TRAIN_RANGE_PATH))["RANGE_COEFFICIENTS"]
DEPLOY_COEFFICIENTS = runpy.run_path(str(DEPLOY_RANGE_PATH))["RANGE_COEFFICIENTS"]
with np.load(TRAIN_PARAMS_PATH) as archive:
    TRAINED_COEFFICIENT_HASH = str(archive["coefficients"])
if TRAINED_COEFFICIENT_HASH != hashlib.sha256(TRAIN_RANGE_PATH.read_bytes()).hexdigest():
    raise ValueError("Depth head training coefficients do not match the archived file")
if any(TRAIN_COEFFICIENTS.get(cls) != values
       for cls, values in DEPLOY_COEFFICIENTS.items()):
    raise ValueError("Package coefficients differ from the depth head training base")


def evaluate(records):
    samples = defaultdict(list)
    for _, _, fx, fy, truth, predictions in records:
        valid = [row for row in truth
                 if row[6] <= 0.02 and row[7] <= 1 and 3 <= row[5] <= 50]
        detections = predictions[1]
        matched = match(detections, valid)
        geometric = CODE.RiskController(320, 320, fx=fx, fy=fy)
        trained = CODE.RiskController(320, 320, fx=fx, fy=fy,
                                      coefficients=TRAIN_COEFFICIENTS)
        deployed = CODE.RiskController(320, 320, fx=fx, fy=fy,
                                      coefficients=DEPLOY_COEFFICIENTS)
        for index, box in matched.items():
            row = valid[index]
            cls = int(row[0])
            old_range = geometric.gap(cls, box[:4])
            factor = box[6] if len(box) > 6 else 1.0
            trained_range = trained.gap(cls, box[:4], factor)
            deployed_range = deployed.gap(cls, box[:4], factor)
            samples[cls].append([row[9], old_range, trained_range, deployed_range])

    classes = {}
    for cls, values in sorted(samples.items()):
        classes[LABELS[cls]] = {
            "estimate_order": ["geometric", "training_coefficients", "package_coefficients"],
            **distances(np.asarray(values, dtype=np.float64), cls),
        }
    return classes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("splits", nargs="+", choices=("rear", "tracking"))
    parser.add_argument("--candidate", default="road_320")
    parser.add_argument("--size", type=int, choices=(320, 384), default=320)
    parser.add_argument("--output", type=Path,
                        default=ROOT / "reports/road_320_final/road_range_ablation.json")
    args = parser.parse_args()

    cv2.setNumThreads(1)
    predictor = model_pair(args.candidate, args.size)
    result = {
        "candidate": args.candidate,
        "input_size": args.size,
        "box_source": "candidate ONNX detections, identical boxes for both estimators",
        "temporal_filter": "disabled",
        "train_coefficients_sha256": TRAINED_COEFFICIENT_HASH,
        "package_coefficients_sha256": hashlib.sha256(DEPLOY_RANGE_PATH.read_bytes()).hexdigest(),
        "package_vehicle_coefficients_match_training": True,
        "splits": {},
    }
    for split in args.splits:
        records = frame_boxes(predictor, split, args.candidate, True, args.size)
        result["splits"][split] = {
            "frames": len(records),
            "classes": evaluate(records),
        }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n",
                           encoding="utf8")
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
