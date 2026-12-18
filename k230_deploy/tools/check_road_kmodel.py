"""Run the K230 simulator on a fixed image sample and compare decoded ONNX boxes."""

import argparse
import hashlib
import json
import random
from pathlib import Path

import cv2
import numpy as np

from evaluate_road import camera, combined_detector, match, session
from road_data import DATA, ROOT, kitti_frames
from road_selection import SAMPLE


def calibration(out, size):
    # Only training frames. Avoid reusing cached validation frames or test data.
    out.mkdir(parents=True, exist_ok=True)
    rng = random.Random(230)
    for source, count in [("local", 72), ("kitti", 80), ("coco", 48)]:
        folder = (DATA if size == 320 else ROOT / f"tmp/road_inputs_{size}") / source
        paths = rng.sample(sorted(folder.glob("*.npy")), count)
        for path in paths:
            rgb = np.load(path)
            cv2.imencode(".png", rgb[:, :, ::-1])[1].tofile(out / f"{source}_{path.stem}.png")
    if len(list(out.glob("*.png"))) != 200:
        raise ValueError("Use a clean calibration directory")


def check_model(name, count, path):
    import nncase
    from PIL import Image

    rng = random.Random(230)
    predict = session(name)
    sim = nncase.Simulator()
    kmodel = (ROOT / "kmodel" / (name + ".kmodel")).read_bytes()
    sim.load_model(kmodel)
    n, channels, height, size = sim.get_input_shape(0)
    directory = SAMPLE if size == 320 else SAMPLE.with_name(f"road_selection_{size}")
    tasks = json.loads((directory / "tasks.json").read_text())
    app = combined_detector(size)
    cache = ROOT / "tmp/road_sim" / hashlib.sha256(kmodel).hexdigest()[:16]
    cache.mkdir(parents=True, exist_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    shape = list(sim.get_output_shape(0))
    anchors = sum((size//stride)**2 for stride in (8, 16, 32))
    if (n, channels, height) != (1, 3, size) or shape not in ([1, 11, anchors], [1, 17, anchors]):
        raise ValueError("Check the exported YOLO shapes")
    results = {}
    road_index = [key for key, (dataset, _) in tasks.items() if dataset == "road"]
    projected = dict(zip(road_index, list(kitti_frames("val"))[::10], strict=True))
    mae = []
    saved = False
    for source in ("road", "vehicle", "person"):
        files = [key for key, (dataset, truth) in tasks.items() if dataset == source and truth]
        results[source] = dict(frames=0, targets=0, onnx=[0, 0], kmodel=[0, 0], common=0)
        for filename in rng.sample(files, count):
            image = np.load(directory / filename)
            inp = np.ascontiguousarray(image.transpose(2, 0, 1)[None])
            cached = cache / (hashlib.sha256(inp).hexdigest() + ".npy")
            if cached.exists():
                output = np.load(cached)
            else:
                sim.set_input_tensor(0, nncase.RuntimeTensor.from_numpy(inp))
                sim.run()
                output = sim.get_output_tensor(0).to_numpy().copy()
                np.save(cached, output)
            if list(output.shape) != shape or not np.isfinite(output).all():
                raise ValueError(filename)
            reference = predict(image)
            matches = []
            entry = results[source]
            truth = tasks[filename][1]
            for key, tensor in (("onnx", reference), ("kmodel", output)):
                boxes = app.postprocess([tensor])
                if source == "person":
                    boxes = [b for b in boxes if b[5] == 6]
                elif source == "vehicle":
                    boxes = [b for b in boxes if b[5] != 6]
                else:
                    boxes = [b for b in boxes if b[5] in (1, 4, 5, 6)]
                identified = match(boxes, truth)
                if key == "kmodel" and identified and not saved:
                    np.save(ROOT / "tmp" / (Path(name).name + "_out.npy"), output)
                    saved = True
                entry[key][0] += len(identified)
                entry[key][1] += len(boxes) - len(identified)
                matches.append(identified)
            common = matches[0].keys() & matches[1].keys()
            entry["common"] += len(common)
            if source == "road":
                file, (fx, fy), rows = projected[filename]
                rows = [r for r in rows if r[5] > 0 and r[6] < 0.65 and r[7] < 3]
                with Image.open(file) as im:
                    sx, sy = size/im.width, size/im.height
                controller = camera(fx*sx, fy*sy, True, size)
                for i in common:
                    cls, l, t, r, b, z, tr, oc, _, near = rows[i]
                    if not np.allclose([cls, l*sx, t*sy, r*sx, b*sy], truth[i]):
                        raise ValueError("Validation cache and KITTI order disagree")
                    if cls != 1 or tr > 0.02 or oc > 1 or not 3 <= z <= 50:
                        continue
                    estimates = []
                    for found in matches:
                        box = found[i]
                        gap = controller.gap(cls, box[:4], box[6] if len(box) > 6 else 1.0)
                        estimates.append(abs(near - gap))
                    mae.append(estimates)
                if mae:
                    entry["common_car_targets"] = len(mae)
                    entry["near_face_car_mae_m"] = np.mean(mae, axis=0).tolist()
            entry["targets"] += len(truth)
            entry["frames"] += 1
            print(source, entry, flush=True)
            path.write_text(json.dumps(results, indent=2) + "\n", encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calibration", type=Path)
    parser.add_argument("--size", type=int, choices=(320, 384), default=320)
    parser.add_argument("--name", default="road_320")
    parser.add_argument("--count", type=int, default=12)
    parser.add_argument("--out", type=Path, default=ROOT / "reports/road_simulator.json")
    args = parser.parse_args()
    if args.calibration:
        calibration(args.calibration, args.size)
    else:
        check_model(args.name, args.count, args.out)
