"""Train bounded per-class corrections on frozen YOLO features and fuse into ONNX.

Only the last 1x1 classification convolution changes. Appended channels are
sigmoid regression outputs; the first 11 values retain their exact semantics.
"""

import argparse
import hashlib
import json
import runpy
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np
import onnx
import onnxruntime as ort
from onnx import numpy_helper

from av2_views import FOLDER, VISIBLE_CLASSES
from evaluate_road import CODE, combined_detector, match
from road_data import DATA, LABELS, ROOT, kitti_frames, read_rgb


CLASSES = tuple(sorted(CODE.DEPTH_CHANNELS, key=CODE.DEPTH_CHANNELS.get))
def levels(size):
    side = size//8
    return ((0, side), (side**2, side//2), (side**2 + (side//2)**2, side//4))


def input_size(model):
    _, channels, height, width = [d.dim_value for d in model.graph.input[0].type.tensor_type.shape.dim]
    if channels != 3 or height != width or width not in (320, 384):
        raise ValueError("Expected a 320- or 384-pixel classifier")
    return width


def training_frames(source, size):
    if source == "kitti":
        from PIL import Image
        for path, (fx, fy), rows in kitti_frames("train"):
            folder = DATA if size == 320 else ROOT / f"tmp/road_inputs_{size}"
            image = np.load(folder / "kitti" / (path.stem + ".npy"))
            with Image.open(path) as im:
                sx, sy = size/im.width, size/im.height
            labels = [[c, x1*sx, y1*sy, x2*sx, y2*sy, z, tr, oc, near]
                      for c, x1, y1, x2, y2, z, tr, oc, _, near in rows]
            yield image, fx*sx, fy*sy, labels
    else:
        groups = defaultdict(list)
        logs = json.loads((FOLDER / "train.json").read_bytes())
        for row in json.loads((FOLDER / "train_expanded.json").read_bytes()):
            if row["log"] not in logs:
                raise ValueError("Only Argoverse 2 training logs are allowed")
            groups[row["image"]].append(row)
        for path, rows in groups.items():
            rgb = read_rgb(FOLDER / path)
            sx, sy = size/rgb.shape[1], size/rgb.shape[0]
            labels = [[VISIBLE_CLASSES[r["category"]], *(np.array(r["box"]) * [sx, sy, sx, sy]),
                       r["z"], 0, 0, r["near"]] for r in rows]
            yield cv2.resize(rgb, (size, size)), rows[0]["fx"]*sx, rows[0]["fy"]*sy, labels


def classifier(graph, level):
    path = f"/model.23/cv3.{level}/cv3.{level}.2/Conv"
    return next(node for node in graph.node if node.name == path)


def runtime(model):
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    return ort.InferenceSession(model.SerializeToString(), sess_options=opts, providers=["CPUExecutionProvider"])


def extend_outputs(model):
    for level, (_, side) in enumerate(levels(input_size(model))):
        name = classifier(model.graph, level).input[0]
        value = onnx.helper.make_tensor_value_info(name, onnx.TensorProto.FLOAT, [1, 80, side, side])
        model.graph.output.append(value)
    return runtime(model)


def extract(detector):
    # Lower score threshold on *training* data to cover potential calibration shifts.
    model = onnx.load(detector)
    size = input_size(model)
    offsets = levels(size)
    net = extend_outputs(model)
    app = combined_detector(size)
    app.confidence_threshold = 0.15
    rows = []
    limits = CODE.ROAD_384_CONFIDENCE if size == 384 else CODE.ROAD_MIN_CONFIDENCE
    saved = limits.copy()
    try:
        limits.update(dict.fromkeys(range(7), 0.15))
        for source_id, source in enumerate(("kitti", "av2")):
            for i, (img, fx, fy, truth) in enumerate(training_frames(source, size), 1):
                inputs = np.ascontiguousarray(img.transpose(2, 0, 1)[None], np.float32) / 255
                output, *features = net.run(None, {net.get_inputs()[0].name: inputs})
                for j, box in match(app.postprocess([output]), truth).items():
                    l, t, r, b, score, cls = box
                    *_, z, trunc, occ, near = truth[j]
                    if cls not in CLASSES or trunc > 0.02 or occ > 1 or not 3 <= z <= 50 or near <= 0:
                        continue
                    if min(l, t, size-r, size-b) <= 1:
                        continue
                    scores = output[0, cls+4]
                    possible = np.flatnonzero(scores == np.float32(score))
                    cx, cy = (l+r)*0.5, (t+b)*0.5
                    delta = abs(output[0, 0, possible]-cx) + abs(output[0, 1, possible]-cy)
                    index = int(possible[delta.argmin()])
                    if delta.min() > 0.001:
                        raise ValueError("Could not recover the feature producing this box")
                    level = 0 if index < offsets[1][0] else 1 if index < offsets[2][0] else 2
                    offset = index - offsets[level][0]
                    vector = features[level].reshape(80, -1)[:, offset]
                    rows.append([source_id, cls, level, near, fy/(b-t), fx/(r-l), score, *vector])
                if i % 500 == 0:
                    print(source, i, "images", len(rows), "targets", flush=True)
    finally:
        limits.update(saved)
    return np.asarray(rows, dtype=np.float64)


def robust_ridge(x, target, penalty):
    # Relative depth residual. Fit intercept without shrinkage, with bounded
    # influence on heavily occluded or mismatched training targets.
    mean = x.mean(axis=0)
    x = x - mean
    weights = np.ones(len(target))
    for _ in range(8):
        bias = np.average(target, weights=weights)
        weighted = x.T*weights
        theta = np.linalg.solve(weighted@x + np.eye(x.shape[1])*penalty, weighted@(target-bias))
        weights = np.minimum(1.0, 0.065/np.maximum(abs(x@theta + bias-target), 1e-5))
    return theta, bias-mean@theta


def train(rows, coefficients):
    missing = set(CLASSES) - set(coefficients)
    if missing:
        raise ValueError(f"Missing range coefficients for classes {sorted(missing)}")
    params = np.zeros((3, len(CLASSES), 81), dtype=np.float32)
    stats = {}
    for out, cls in enumerate(CLASSES):
        b, h, w, delta, _, _ = coefficients[cls]
        group = rows[(rows[:, 1] == cls) & (rows[:, 6] >= (0.20 if cls == 6 else 0.30))]
        report = stats[LABELS[cls]] = dict(kitti=int((group[:, 0] == 0).sum()),
                                           av2=int((group[:, 0] == 1).sum()), levels=[])
        for level in range(3):
            subset = group[group[:, 2] == level]
            report["levels"].append(len(subset))
            if len(subset) < 16:
                continue
            estimated = b + h*subset[:, 4] + w*subset[:, 5] - delta
            residual = np.log(subset[:, 3] / estimated.clip(min=1.0))
            penalty = {0: 500, 1: 1500, 3: 100, 4: 200, 5: 500, 6: 500}[cls]
            theta, bias = robust_ridge(subset[:, 7:], residual, penalty)
            # At sigmoid(0) the derivative is 0.25. A 0.4 output span adds
            # a smooth +/-20% bound to the multiplicative depth correction.
            params[level, out] = np.r_[theta, bias] * (4.0/CODE.DEPTH_CORRECTION_SCALE)
    return params, stats


def fuse(detector, params, output):
    model = onnx.load(detector)
    graph = model.graph
    weights = {item.name: item for item in graph.initializer}
    for level in range(3):
        node = classifier(graph, level)
        for key, extra in zip(node.input[1:], (params[level, :, :80, None, None], params[level, :, 80])):
            before = numpy_helper.to_array(weights[key])
            if before.shape[0] != 7:
                raise ValueError("Expected the seven-class base model")
            weights[key].CopyFrom(numpy_helper.from_array(np.concatenate([before, extra]), name=key))
    count = 7 + len(CLASSES)
    changed = set()
    for node in graph.node:
        if node.name in ("/model.23/Reshape", "/model.23/Reshape_1", "/model.23/Reshape_2"):
            shape = [1, 64+count, -1]
        elif node.name == "/model.23/Split":
            shape = [64, count]
        else:
            continue
        name = node.input[1]
        weights[name].CopyFrom(numpy_helper.from_array(np.array(shape, dtype=np.int64), name=name))
        changed.add(node.name)
    if len(changed) != 4:
        raise ValueError("Verify exporter version and output head")
    del graph.value_info[:]
    graph.output[0].type.tensor_type.shape.dim[1].dim_value = count+4
    model.metadata_props.add(key="depth_channels", value=json.dumps(CODE.DEPTH_CHANNELS))
    model.metadata_props.add(key="depth_correction_scale", value=str(CODE.DEPTH_CORRECTION_SCALE))
    model = onnx.shape_inference.infer_shapes(model, strict_mode=True)
    onnx.checker.check_model(model, full_check=True)
    # Check both the unchanged original outputs and the added sigmoid values.
    base = extend_outputs(onnx.load(detector))
    fused = runtime(model)
    for i, (img, *_) in enumerate(training_frames("kitti", input_size(model))):
        inp = {base.get_inputs()[0].name: np.ascontiguousarray(img.transpose(2, 0, 1)[None], np.float32)/255}
        original, *feats = base.run(None, inp)
        result = fused.run(None, inp)[0]
        logits = np.concatenate([params[k, :, :-1]@v.reshape(80, -1)+params[k, :, -1:]
                                 for k, v in enumerate(feats)], axis=1)
        np.testing.assert_allclose(result[:, :11], original, atol=0.0005, rtol=1e-5)
        np.testing.assert_allclose(result[0, 11:], 1/(1+np.exp(-logits)), atol=0.00002)
        if i == 15:
            break
    output.parent.mkdir(exist_ok=True, parents=True)
    onnx.save(model, output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--detector", type=Path, default=ROOT / "onnx/road_detector_320.onnx")
    parser.add_argument("--coefficients", type=Path, default=ROOT / "models/road_range.py")
    parser.add_argument("--params", type=Path, default=ROOT / "models/road_depth.npz")
    parser.add_argument("--output", type=Path, default=ROOT / "onnx/road_320.onnx")
    parser.add_argument("--features", type=Path, help="Reuse extracted rows for this detector")
    parser.add_argument("--reuse", action="store_true", help="Rebuild from previously fitted parameters")
    args = parser.parse_args()
    cv2.setNumThreads(1)
    if args.reuse and args.features:
        raise ValueError("--features cannot be combined with --reuse")
    base_hash = hashlib.sha256(args.detector.read_bytes()).hexdigest()
    coeff_hash = hashlib.sha256(args.coefficients.read_bytes()).hexdigest()
    if args.reuse:
        archive = np.load(args.params)
        if archive["detector"] != base_hash or archive["coefficients"] != coeff_hash:
            raise ValueError("Weights or range coefficients changed. Retrain the depth corrections.")
        parameters = archive["params"]
    else:
        coeff = runpy.run_path(str(args.coefficients))["RANGE_COEFFICIENTS"]
        cache = ROOT / "tmp" / ("depth_features_" + base_hash[:16] + ".npy")
        if args.features:
            if args.features.resolve() != cache.resolve():
                raise ValueError("Feature cache name does not match the detector hash")
            extracted = np.load(cache)
            if (extracted.ndim != 2 or extracted.shape[1] != 87 or not len(extracted)
                    or not np.isfinite(extracted).all()):
                raise ValueError("Invalid extracted feature cache")
        else:
            extracted = extract(args.detector)
            np.save(cache, extracted)
        parameters, summary = train(extracted, coeff)
        args.params.parent.mkdir(exist_ok=True, parents=True)
        np.savez(args.params, params=parameters, detector=base_hash, coefficients=coeff_hash)
        args.params.with_suffix(".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf8")
        print(summary, flush=True)
    fuse(args.detector, parameters, args.output)
    print("Verified 16 images and exported", args.output, flush=True)
