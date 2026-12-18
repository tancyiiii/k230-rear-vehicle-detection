"""Compare the previous dual model with the trained road model at board thresholds."""

import argparse
import hashlib
import json
import runpy
import time
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np

from evaluate_range import board, detector, session
from road_data import COCO, LABELS, ROOT, coco_labels, kitti_frames, read_rgb


CODE = board()
COEFFICIENTS = runpy.run_path(str(ROOT / "board/road_range.py"))["RANGE_COEFFICIENTS"]


def camera(fx, fy, learned, size=320):
    return CODE.RiskController(size, size, fx=fx, fy=fy,
                               coefficients=COEFFICIENTS if learned else None)


def combined_detector(size=320):
    app = detector(CODE)
    app.rgb888p_size = [size, size]
    app.class_map = CODE.ROAD_CLASS_MAP
    thresholds = CODE.ROAD_384_CONFIDENCE if size == 384 else CODE.ROAD_MIN_CONFIDENCE
    app.confidence_threshold = min(thresholds.values())
    return app


def model_pair(candidate, size=320):
    vehicles, people = detector(CODE), detector(CODE, person=True)
    vehicle_net, person_net = session("vehicle_range_320"), session("person_only_320")
    road = combined_detector(size)
    road_net = session(candidate) if candidate else None

    def infer(rgb, larger=None):
        dual = vehicles.postprocess([vehicle_net(rgb)]) + people.postprocess([person_net(rgb)])
        if not road_net:
            return dual, dual
        boxes = road.postprocess([road_net(larger if larger is not None else rgb)])
        if size != 320:
            for box in boxes:
                box[:4] = [coord * 320/size for coord in box[:4]]
        return dual, boxes
    return infer


def match(detections, labels):
    matches = {}
    for detection in sorted(detections, key=lambda row: row[4], reverse=True):
        candidates = [(CODE._box_iou(detection[:4], row[1:5]), i)
                      for i, row in enumerate(labels) if i not in matches and row[0] == detection[5]]
        iou, index = max(candidates, default=(0, -1))
        if iou >= 0.5:
            matches[index] = detection
    return matches


def distances(values, cls, near_face=True):
    data = np.asarray(values)
    depth = data[:, 0]
    absolute = np.abs(data[:, 1:] - depth[:, None])
    result = dict(n=len(data), mae=absolute.mean(axis=0).tolist(),
                  mape=(absolute / depth[:, None]).mean(axis=0).tolist(),
                  bias=(data[:, 1:] - depth[:, None]).mean(axis=0).tolist(),
                  p90=np.percentile(absolute, 90, axis=0).tolist())
    limits = (0, 15, 40, 50) if cls == 6 else (0, 10, 25, 50)
    result["bins"] = {}
    for lower, upper in zip(limits[:-1], limits[1:]):
        mask = (depth > lower) & (depth <= upper)
        if mask.any():
            result["bins"][f"{lower}-{upper}"] = dict(n=int(mask.sum()),
                mae=absolute[mask].mean(axis=0).tolist(),
                bias=(data[mask, 1:] - depth[mask, None]).mean(axis=0).tolist())
    for index, boundary in enumerate((15, 40) if cls == 6 else (10, 25)):
        near = np.abs(depth - boundary) <= (2 if boundary <= 15 else 3)
        if near.any():
            truth = depth[near, None] <= boundary
            predicted = data[near, 1:] <= boundary
            result[str(boundary)] = dict(n=int(near.sum()), mae=absolute[near].mean(axis=0).tolist(),
                                         missed=(truth & ~predicted).sum(axis=0).tolist(),
                                         early=(~truth & predicted).sum(axis=0).tolist())
            if near_face and cls in COEFFICIENTS:
                limit = boundary * (1 + COEFFICIENTS[cls][4 + index])
                result[str(boundary)]["margin_limit_m"] = limit
                result[str(boundary)]["with_margin_missed"] = int(
                    ((depth <= boundary) & (data[:, 2] > limit)).sum())
                result[str(boundary)]["with_margin_early"] = int(
                    ((depth > boundary) & (data[:, 2] <= limit)).sum())
                result[str(boundary)]["baseline_missed_all"] = int(
                    ((depth <= boundary) & (data[:, 1] > boundary)).sum())
                result[str(boundary)]["baseline_early_all"] = int(
                    ((depth > boundary) & (data[:, 1] <= boundary)).sum())
    return result


def geometry():
    estimates = defaultdict(list)
    old = camera(160/np.sqrt(3), 160/np.sqrt(3)*16/9, False)
    new = camera(old.fx, old.fy, True)
    for _, (fx, fy), labels in kitti_frames("val"):
        for cls, x1, y1, x2, y2, z, trunc, occ, _, front in labels:
            if trunc > 0.02 or occ > 1 or not 3 <= z <= 50:
                continue
            w, h = (x2-x1)*old.fx/fx, (y2-y1)*old.fy/fy
            if max(w, h) >= 318:
                continue
            box = [160-w/2, 160-h/2, 160+w/2, 160+h/2]
            old_z, new_z = old.measure(cls, box), new.measure(cls, box)
            estimates[cls].append([z, old_z, new_z, front, old_z, new_z - new.near_offset(cls, box)])
    return {LABELS[k]: dict(center=distances(np.asarray(v)[:, :3], k, near_face=False),
                            near_face=distances(np.asarray(v)[:, 3:], k))
            for k, v in sorted(estimates.items())}


def project_frames(split, size=320):
    from train_range_head import samples, read_sample

    with ZipFile(ROOT.parent / "后方来车.zip") as z:
        for name in samples(z, split):
            image, rows = read_sample(z, name, size)
            labels = [[int(c), size*(x-w/2), size*(y-h/2), size*(x+w/2), size*(y+h/2)]
                      for c, x, y, w, h in rows]
            yield image, labels


def person_frames(size=320):
    labels = coco_labels("val2017")
    if len(labels) != 5000:
        raise ValueError("Incomplete COCO val2017")
    for index, rows in labels.items():
        rgb = read_rgb(COCO / "val2017" / f"{index:012d}.jpg")
        h, w = rgb.shape[:2]
        truth = [[cls, x1*size/w, y1*size/h, x2*size/w, y2*size/h]
                 for cls, x1, y1, x2, y2 in rows if cls == 6]
        yield cv2.resize(rgb, (size, size)), truth


def stats(total, predicted, hits):
    return dict(targets=total, tp=hits, fp=predicted-hits, precision=hits/max(1, predicted),
                recall=hits/max(1, total), f1=2*hits/max(1, total+predicted))


def detection(infer, dataset, size=320):
    test_person = dataset == "coco"
    frames = person_frames() if test_person else project_frames(dataset)
    if size != 320:
        other = person_frames(size) if test_person else project_frames(dataset, size)
    targets = Counter()
    found = [Counter(), Counter()]
    hits = [Counter(), Counter()]
    reserved = [np.zeros(3, dtype=int), np.zeros(3, dtype=int)]
    size_errors = []
    for count, (image, labels) in enumerate(frames, 1):
        targets.update(r[0] for r in labels)
        identified = []
        larger = next(other)[0] if size != 320 else None
        for i, detections in enumerate(infer(image, larger)):
            relevant = [d for d in detections if (d[5] == 6) == test_person]
            found[i].update(d[5] for d in relevant)
            matches = match(relevant, labels)
            identified.append(matches)
            hits[i].update(d[5] for d in matches.values())
            if test_person and (count-1) % 10:
                reserved[i] += [len(labels), len(relevant), len(matches)]
        for j in identified[0].keys() & identified[1].keys():
            x1, y1, x2, y2 = labels[j][1:5]
            if x2 <= x1 or y2 <= y1:
                continue
            size_errors.append([[abs((row[j][2]-row[j][0])/(x2-x1)-1),
                                 abs((row[j][3]-row[j][1])/(y2-y1)-1)] for row in identified])
    result = dict(frames=count)
    if size_errors:
        result["common"] = dict(n=len(size_errors), wh_mape=np.mean(size_errors, axis=0).tolist())
    for i, name in enumerate(("dual", "single")):
        result[name] = {LABELS[k]: stats(n, found[i][k], hits[i][k]) for k,n in sorted(targets.items())}
        result[name]["all"] = stats(targets.total(), found[i].total(), hits[i].total())
        if test_person:
            result[name]["reserved_4500"] = stats(*reserved[i].tolist())
    return result


def benchmark(candidate, size=320):
    car, person, single = detector(CODE), detector(CODE, True), combined_detector(size)
    dual = [(session("vehicle_range_320"), car), (session("person_only_320"), person)]
    variants = [dual, [(session(candidate), single)]]
    samples = [[], []]
    for count, path in enumerate(sorted((ROOT / "dataset/valid/images").glob("*.jpg"))[::4]):
        rgb = read_rgb(path)
        images = [cv2.resize(rgb, (s, s)) for s in (320, size)]
        for version in (count % 2, 1-count % 2):
            start = time.perf_counter()
            for predict, app in variants[version]:
                app.postprocess([predict(images[version])])
            if count >= 6:
                samples[version].append(1000 * (time.perf_counter() - start))
    return dict(frames=len(samples[0]), backend="ONNX Runtime CPU, 4 threads, input cast + inference + decode",
                median_ms=np.median(samples, axis=1).tolist(), p90_ms=np.percentile(samples, 90, axis=1).tolist())


def frame_boxes(infer, split, candidate, use_cache, size=320):
    """Reuse exactly the same post-NMS boxes for range and threshold comparisons."""
    if split == "rear":
        from rear_holdout import rear_frames
        frames = rear_frames()
    else:
        frames = kitti_frames(split)
    expected = {"tracking": 4223, "val": 3769, "rear": 404}[split]
    if use_cache:
        fingerprint = hashlib.sha256()
        fingerprint.update(str((size, CODE.ROAD_MIN_CONFIDENCE, CODE.ROAD_384_CONFIDENCE)).encode())
        models = ["vehicle_range_320", "person_only_320"] + ([candidate] if candidate else [])
        files = [ROOT / "onnx" / (name + ".onnx") for name in models]
        files.extend([ROOT / "board/rear_vehicle_yolo11.py",
                      ROOT / "tools/road_data.py", ROOT / "tools/rear_holdout.py",
                      ROOT / "tools/evaluate_range.py", Path(__file__)])
        for file in files:
            fingerprint.update(file.read_bytes())
        path = ROOT / "tmp/road_boxes" / (split + "_" + fingerprint.hexdigest()[:20] + ".json")
        if path.exists():
            records = json.loads(path.read_bytes())
            if len(records) != expected:
                raise ValueError(f"Incomplete prediction cache {path}")
            return records
    records = []
    for count, (path_src, (fx, fy), labels) in enumerate(frames, 1):
        image = read_rgb(path_src)
        h, w = image.shape[:2]
        sx, sy = 320/w, 320/h
        sequence = path_src.parent.name if split == "tracking" else path_src.stem
        stamp = int(path_src.stem)*100 if split == "tracking" else 0
        truth = [[cls, x1*sx, y1*sy, x2*sx, y2*sy, z, trunc, occ, track_id, front]
                 for cls, x1, y1, x2, y2, z, trunc, occ, track_id, front in labels]
        larger = cv2.resize(image, (size, size)) if size != 320 else None
        boxes = infer(cv2.resize(image, (320, 320)), larger)
        records.append((sequence, stamp, fx*sx, fy*sy, truth, boxes))
        if count % 500 == 0:
            print(split, count, "frames", flush=True)
    if len(records) != expected:
        raise ValueError(f"{len(records)} of {expected} frames available")
    if use_cache:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(records, allow_nan=False), encoding="utf8")
    return records


def actual_range(records, split, same_candidate=False, size=320):
    by_class = defaultdict(list)
    counts = defaultdict(lambda: [0, 0, 0])
    detection_counts = defaultdict(lambda: [[0, 0], [0, 0]])
    all_errors = [defaultdict(list), defaultdict(list)]
    center = defaultdict(list)
    total_danger = defaultdict(lambda: [0, 0, 0])
    total_outside = defaultdict(lambda: [0, 0, 0])
    unmatched_danger = defaultdict(lambda: [0, 0])
    matched_inside = defaultdict(lambda: [0, 0, 0])
    matched_outside = defaultdict(lambda: [0, 0, 0])
    velocities = defaultdict(list)
    previous = {}
    last_sequence = None
    for sequence, stamp, fx, fy, truth, predictions in records:
        if last_sequence != sequence:
            cameras = [camera(fx, fy, False), camera(fx*size/320, fy*size/320, True, size)]
            trackers = [CODE.SimpleTracker(), CODE.SimpleTracker(motion=True)]
            last_sequence = sequence
        pairs = []
        if same_candidate:
            predictions = (predictions[1], predictions[1])
        for i, boxes in enumerate(predictions):
            scale = size / 320 if i == 1 else 1.0
            if scale != 1.0:
                boxes = [[v*scale for v in row[:4]] + row[4:] for row in boxes]
            valid_truth = [row for row in truth
                           if row[6] <= 0.02 and row[7] <= 1 and 3 <= row[5] <= 50]
            raw_matches = match(boxes, valid_truth)
            for box in boxes:
                detection_counts[box[5]][i][0] += 1
            for box in raw_matches.values():
                detection_counts[box[5]][i][1] += 1
            tracks = trackers[i].update(boxes, stamp)
            current, _ = cameras[i].evaluate(tracks, stamp)
            measured = [[v/scale for v in t["bbox"]]+[t["score"], t["class_id"], t["distance_m"], t["center_m"],
                                   t["risk"], t["speed_mps"], t["id"]] for t in current]
            pairs.append(match(measured, truth))
            if split == "tracking":
                used = {box[10] for box in pairs[-1].values()}
                for box in measured:
                    if box[8] == 2 and box[10] not in used:
                        unmatched_danger[box[5]][i] += 1
        for j, row in enumerate(truth):
            cls, z, trunc, occ = row[0], row[5], row[6], row[7]
            if trunc > 0.02 or occ > 1 or not 3 <= z <= 50:
                continue
            counts[cls][0] += 1
            danger = row[9] <= (15 if cls == 6 else 10)
            counter = total_danger[cls] if danger else total_outside[cls]
            counter[0] += 1
            for i, matched in enumerate(pairs):
                if j in matched:
                    counts[cls][i+1] += 1
                    all_errors[i][cls].append(abs(row[9]-matched[j][6]))
                    if matched[j][8] == 2:
                        counter[i+1] += 1
            if j in pairs[0] and j in pairs[1]:
                before, after = pairs[0][j], pairs[1][j]
                by_class[cls].append([row[9], before[6], after[6]])
                center[cls].append([z, before[7], after[7]])
                if split == "tracking":
                    key = (sequence, row[8])
                    if key in previous:
                        prev_stamp, prev_z, id0, id1 = previous[key]
                        if stamp == prev_stamp+100 and (id0, id1) == (before[10], after[10]):
                            speed = (prev_z-row[9])*10
                            velocities[cls].append([abs(before[9]-speed), abs(after[9]-speed)])
                    previous[key] = stamp, row[9], before[10], after[10]
                    status = matched_inside[cls] if danger else matched_outside[cls]
                    status[0] += 1
                    status[1] += int(before[8] == 2)
                    status[2] += int(after[8] == 2)
    classes = {}
    for k, n in sorted(counts.items()):
        detector_stats = []
        for predictions, true_positives in detection_counts[k]:
            detector_stats.append(dict(predictions=predictions, tp=true_positives,
                                       precision=true_positives/max(1, predictions),
                                       recall=true_positives/max(1, n[0])))
        item = dict(targets_and_matched=n, common=distances(by_class[k], k) if by_class[k] else {},
                    center=distances(center[k], k, False) if center[k] else {},
                    mae_all_matches=[float(np.mean(err[k])) if err[k] else None for err in all_errors],
                    detector_metrics=detector_stats)
        if split == "tracking":
            item.update(danger_total_and_confirmed=total_danger[k],
                        outside_total_and_confirmed=total_outside[k],
                        unmatched_danger=unmatched_danger[k],
                        common_danger_confirmed=matched_inside[k], common_outside_confirmed=matched_outside[k],
                        speed_samples=len(velocities[k]),
                        speed_mae=np.mean(velocities[k], axis=0).tolist() if velocities[k] else [])
        classes[LABELS[k]] = item
    return dict(frames=len(records), classes=classes)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tasks", nargs="+", choices=("geometry", "test", "valid", "coco", "val", "tracking", "rear", "benchmark"))
    parser.add_argument("--candidate", default="road_320")
    parser.add_argument("--size", type=int, default=320, choices=(320, 384))
    parser.add_argument("--scores", type=float, nargs=7)
    parser.add_argument("--coefficients", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--same-detector", action="store_true", help="Use the old detector twice")
    group.add_argument("--same-candidate", action="store_true", help="Compare both methods on identical new boxes")
    parser.add_argument("--cache-boxes", action="store_true")
    parser.add_argument("--output", type=Path, default=ROOT / "reports")
    args = parser.parse_args()
    if args.coefficients:
        COEFFICIENTS = runpy.run_path(str(args.coefficients))["RANGE_COEFFICIENTS"]
    thresholds = CODE.ROAD_384_CONFIDENCE if args.size == 384 else CODE.ROAD_MIN_CONFIDENCE
    if args.scores:
        thresholds.update(dict(enumerate(args.scores)))
    args.output.mkdir(parents=True, exist_ok=True)
    cv2.setNumThreads(1)
    predictor = None
    for task in args.tasks:
        if task == "geometry":
            result = geometry()
        elif task == "benchmark":
            result = benchmark(args.candidate, args.size)
        else:
            if predictor is None:
                predictor = model_pair(None if args.same_detector else args.candidate, args.size)
            if task in ("val", "tracking", "rear"):
                records = frame_boxes(predictor, task, None if args.same_detector else args.candidate,
                                      args.cache_boxes, args.size)
                result = actual_range(records, task, args.same_candidate, args.size)
                result["detectors"] = ["dual", "dual"] if args.same_detector else [
                    args.candidate if args.same_candidate else "dual", args.candidate]
                result["range_methods"] = ["geometric", "trained"]
            else:
                if args.same_candidate:
                    parser.error("--same-candidate is for val, tracking or rear")
                result = detection(predictor, task, args.size)
        result["input_size"] = args.size
        result["thresholds"] = thresholds
        text = json.dumps(result, indent=2, allow_nan=False)
        (args.output / ("road_" + task + ".json")).write_text(text + "\n", encoding="utf8")
        print(task, text, flush=True)
