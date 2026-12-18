"""Replay real detections only from KITTI tracking's development sequences."""

import argparse
import json
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np

from evaluate_road import CODE, COEFFICIENTS, combined_detector, match, session
from road_data import LABELS, kitti_frames, read_rgb


def prepare(candidate, path):
    app = combined_detector()
    predict = session(candidate)
    records = []
    for file, (fx, fy), rows in kitti_frames("development"):
        rgb = read_rgb(file)
        height, width = rgb.shape[:2]
        sx, sy = 320/width, 320/height
        truth = [[c, x1*sx, y1*sy, x2*sx, y2*sy, z, tr, oc, track, near]
                 for c, x1, y1, x2, y2, z, tr, oc, track, near in rows]
        boxes = app.postprocess([predict(cv2.resize(rgb, (320, 320)))])
        records.append((file.parent.name, 100*int(file.stem), fx*sx, fy*sy, truth, boxes))
        if len(records) % 500 == 0:
            print(len(records), "frames", flush=True)
    if len(records) != 3785:
        raise ValueError("Incomplete tracking development set")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records), encoding="utf8")


def replay(records, controller=CODE.RiskController, tracker=None, coefficients=None):
    last = None
    values = defaultdict(list)
    for sequence, stamp, fx, fy, truth, boxes in records:
        if sequence != last:
            camera = controller(320, 320, fx=fx, fy=fy, coefficients=coefficients or COEFFICIENTS)
            tracks = tracker() if tracker else CODE.SimpleTracker(motion=True)
            last = sequence
            previous = {}
        current, _ = camera.evaluate(tracks.update(boxes, stamp), stamp)
        predicted = [t["bbox"]+[t["score"], t["class_id"], t["distance_m"], t["speed_mps"],
                                 t["risk"], t["id"]] for t in current]
        for idx, box in match(predicted, truth).items():
            cls, *_, z, tr, oc, track, near = truth[idx]
            if tr > 0.02 or oc > 1 or not 3 <= z <= 50:
                continue
            est, velocity, risk, ident = box[6:]
            v_error = None
            if track in previous:
                last_stamp, last_near, last_id = previous[track]
                if stamp == last_stamp+100 and ident == last_id:
                    v_error = abs(velocity - (last_near-near)*10)
            previous[track] = stamp, near, ident
            values[cls].append([abs(near-est), v_error, near <= (15 if cls == 6 else 10),
                                risk == 2, near, est])
    scores = {}
    for cls, rows in values.items():
        delta, speed, danger, confirmed, near, estimate = np.array(rows, dtype=float).T
        scores[LABELS[cls]] = dict(n=len(rows), mae=delta.mean(), p90=np.percentile(delta, 90),
            approaching_mae=delta[near <= 15].mean() if np.any(near <= 15) else None,
            bias=np.mean(estimate-near),
            speed_count=int(np.isfinite(speed).sum()), speed_mae=np.nanmean(speed),
            missed=int((danger*(1-confirmed)).sum()), early=int(((1-danger)*confirmed).sum()))
    return scores


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", help="Model to use for preparing development detections")
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    cv2.setNumThreads(1)
    if args.candidate:
        prepare(args.candidate, args.data)
    print(json.dumps(replay(json.loads(args.data.read_bytes())), indent=2))
