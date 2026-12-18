"""Evaluate the deployed Python postprocessor, geometry and tracker on the host."""
import argparse
import ast
import json
import math
import time
from collections import defaultdict
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def board(old=False):
    if old:
        with ZipFile(ROOT / "rear_vehicle_320_rollback.zip") as z:
            source = z.read("rear_vehicle/rear_vehicle_yolo11.py").decode("utf-8")
    else:
        source = (ROOT / "board/rear_vehicle_yolo11.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    names = {"SimpleTracker", "RiskController", "DetectionApp", "_clamp", "_box_iou"}
    tree.body = [node for node in tree.body if isinstance(node, ast.Assign)
                 or getattr(node, "name", "") in names]
    clock = SimpleNamespace(ticks_diff=lambda a, b: a - b)
    scope = dict(math=math, np=np, AIBase=object, time=clock)
    exec(compile(tree, "board", "exec"), scope)
    return SimpleNamespace(**scope)


def detector(code, person=False):
    app = code.DetectionApp.__new__(code.DetectionApp)
    app.rgb888p_size = [320, 320]
    app.x_factor = app.y_factor = 1.0
    app.target_class_index = 0 if person else None
    app.confidence_threshold = 0.20 if person else code.CONFIDENCE_THRESHOLD
    app.class_map = code.PERSON_CLASS_MAP if person else code.VEHICLE_CLASS_MAP
    return app


def session(name):
    import onnxruntime as ort
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    path = ROOT / "onnx" / (name + ".onnx")
    model = ort.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])
    key = model.get_inputs()[0].name

    def predict(image):
        inputs = image.transpose(2, 0, 1)[None].astype(np.float32) / 255
        return model.run(None, {key: inputs})[0]
    return predict


def vehicle_eval(archive):
    from train_range_head import read_sample, samples

    codes = [board(True), board()]
    apps = [detector(code) for code in codes]
    models = [session("best_320"), session("vehicle_range_320")]
    errors = [{}, {}]
    predictions = [0, 0]
    count = 0
    with ZipFile(archive) as z:
        names = samples(z, "test")
        assert names
        for name in names:
            image, rows = read_sample(z, name)
            count += len(rows)
            truth = []
            for cls, x, y, w, h in rows:
                truth.append((int(cls), [(x-w/2)*320, (y-h/2)*320, (x+w/2)*320, (y+h/2)*320]))
            for i, predict in enumerate(models):
                boxes = apps[i].postprocess([predict(image)])
                predictions[i] += len(boxes)
                available = set(range(len(truth)))
                for box in boxes:
                    matches = [(codes[i]._box_iou(box[:4], truth[j][1]), j)
                               for j in available if truth[j][0] == box[5]]
                    iou, j = max(matches, default=(0, -1))
                    if iou < 0.5:
                        continue
                    available.remove(j)
                    target = truth[j][1]
                    errors[i][name, j] = [abs((box[k+2]-box[k]) / (target[k+2]-target[k]) - 1)
                                          for k in (0, 1)]
    common = sorted(errors[0].keys() & errors[1].keys())
    result = dict(images=len(names), targets=count, common=len(common))
    for i, key in enumerate(("old", "new")):
        tp = len(errors[i])
        sizes = np.mean([errors[i][k] for k in common], axis=0)
        result[key] = dict(tp=tp, fp=predictions[i]-tp, precision=tp/predictions[i],
                           recall=tp/count, width_mape=float(sizes[0]), height_mape=float(sizes[1]))
    return result


def person_eval():
    import cv2
    original = session("person_320")
    compact = session("person_only_320")
    files = sorted((ROOT / "datasets/coco128/images/train2017").glob("*.jpg"))
    assert files
    box_error = score_error = 0
    for file in files:
        image = cv2.imdecode(np.fromfile(file, np.uint8), cv2.IMREAD_COLOR)
        rgb = cv2.resize(image, (320, 320))[:, :, ::-1]
        delta = np.abs(original(rgb)[:, :5] - compact(rgb))
        box_error = max(box_error, float(delta[:, :4].max()))
        score_error = max(score_error, float(delta[:, 4].max()))
    return dict(images=len(files), max_box_delta_px=box_error, max_score_delta=score_error)


def benchmark():
    import cv2
    versions = []
    for old in (True, False):
        code = board(old)
        names = ("best_320", "person_320") if old else ("vehicle_range_320", "person_only_320")
        versions.append([(session(name), detector(code, person=i == 1))
                         for i, name in enumerate(names)])
    timings = [[], []]
    files = sorted((ROOT / "dataset/valid/images").glob("*.jpg"))[::8]
    for index, path in enumerate(files):
        image = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        rgb = cv2.resize(image, (320, 320))[:, :, ::-1]
        for version in (index % 2, 1 - index % 2):
            start = time.perf_counter()
            for predict, app in versions[version]:
                app.postprocess([predict(rgb)])
            if index >= 5:
                timings[version].append(1000 * (time.perf_counter() - start))
    return dict(frames=len(timings[0]), runtime="ONNX Runtime CPU, 4 threads, both models + postprocess",
                median_ms=np.median(timings, axis=1).tolist(),
                p90_ms=np.percentile(timings, 90, axis=1).tolist())


def geometry():
    # Reproject labelled spans onto a virtual full-frame 16:9 camera, using
    # its exact intrinsics. Isolate geometry from detector and integer rounding.
    old, new = board(True), board()
    before, after = old.RiskController(320), new.RiskController(320)
    errors = defaultdict(list)
    classes = {"Car": 1, "Van": 4, "Truck": 5, "Pedestrian": 6}
    with ZipFile(ROOT / "tmp/data_object_label_2.zip") as labels, \
            ZipFile(ROOT / "tmp/data_object_calib.zip") as calib:
        for name in sorted(labels.namelist()):
            if not name.endswith(".txt"):
                continue
            camera = calib.read(name.replace("label_2", "calib")).decode().splitlines()
            p2 = next(line for line in camera if line.startswith("P2:")).split()[1:]
            for line in labels.read(name).decode().splitlines():
                row = line.split()
                if row[0] not in classes or float(row[1]) != 0 or int(row[2]) != 0:
                    continue
                z = float(row[13])
                if not 5 <= z <= 40:
                    continue
                x1, y1, x2, y2 = map(float, row[4:8])
                w = (x2 - x1) * after.fx / float(p2[0])
                h = (y2 - y1) * after.fy / float(p2[5])
                if max(w, h) >= 318:
                    continue
                box = [160-w/2, 160-h/2, 160+w/2, 160+h/2]
                cls = classes[row[0]]
                track = old.SimpleTracker().update([box + [1, cls]], 0)
                before.evaluate(track, 0)
                errors[row[0]].append([z, track[0]["distance_m"], after.measure(cls, box)])
    result = {}
    for key, measurements in errors.items():
        data = np.array(measurements)
        delta = np.abs(data[:, 1:] - data[:, :1])
        result[key] = dict(count=len(data), mae_m=delta.mean(axis=0).tolist(),
                           mape=(delta / data[:, :1]).mean(axis=0).tolist())
    return result


def replay():
    result = {}
    for key, code in (("old", board(True)), ("new", board())):
        rng = np.random.default_rng(230)
        controller = code.RiskController(320)
        residuals = []
        for speed in (0, 3, 8):
            for _ in range(40):
                tracker = code.SimpleTracker()
                for frame in range(36):
                    stamp = 75 * frame
                    z = 27 - speed * stamp / 1000
                    fx = 160 / math.tan(math.radians(60))
                    w = fx * 1.8 / z * (1 + rng.normal(0, 0.055))
                    h = fx * 16 / 9 * 1.5 / z * (1 + rng.normal(0, 0.055))
                    x, y = rng.uniform(159.5, 160.5, size=2)
                    box = [x-w/2, y-h/2, x+w/2, y+h/2]
                    if key == "old":
                        box = list(map(int, box))
                    tracks = tracker.update([box + [0.9, 1]], stamp)
                    current, _ = controller.evaluate(tracks, stamp)
                    track = current[0]
                    if frame >= 2:
                        residuals.append([abs(track["distance_m"] - z), abs(track["speed_mps"] - speed)])
        result[key] = dict(zip(("distance_mae_m", "speed_mae_mps"), np.mean(residuals, axis=0).tolist()))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    methods = {"vehicle": lambda: vehicle_eval(args.archive), "person": person_eval,
               "geometry": geometry, "replay": replay, "benchmark": benchmark}
    parser.add_argument("tasks", nargs="+", choices=methods)
    parser.add_argument("--archive", type=Path, default=ROOT.parent / "后方来车.zip")
    args = parser.parse_args()
    for task in args.tasks:
        result = json.dumps(methods[task](), indent=2)
        print(task, result, flush=True)
        (ROOT / "reports" / ("range_" + task + ".json")).write_text(result + "\n", encoding="utf-8")
