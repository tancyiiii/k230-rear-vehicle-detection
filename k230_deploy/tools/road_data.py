"""Read original K230 images, KITTI metric labels and COCO road classes."""

import argparse
import json
import math
from pathlib import Path
from zipfile import ZipFile

import cv2
import numpy as np


ROOT = Path(__file__).resolve().parents[1]
KITTI = ROOT / "tmp/kitti_online"
COCO = ROOT / "tmp/coco_road"
DATA = ROOT / "tmp/road_inputs"
LABELS = ("bus", "car", "microbus", "motorbike", "pickup-van", "truck", "person")
KITTI_CLASSES = {"Car": 1, "Van": 4, "Truck": 5, "Pedestrian": 6}
# These sequences have no frame overlap with the OpenPCDet object train
# split. Keep entire sequences held out, including neighbouring video frames.
TRACKING_HOLDOUT = (1, 4, 7, 8, 15, 19, 20)
TRACKING_DEVELOPMENT = tuple(i for i in range(21) if i not in TRACKING_HOLDOUT)
COCO_CLASSES = {1: 6, 3: 1, 4: 3, 6: 0, 8: 5}


def read_rgb(path):
    data = cv2.imdecode(np.fromfile(path, dtype=np.uint8), cv2.IMREAD_COLOR)
    return cv2.cvtColor(data, cv2.COLOR_BGR2RGB)


def kitti_frames(split):
    """Yield path, focal lengths and [class, x1,y1,x2,y2,Z,trunc,occ,id,front_Z]."""
    tracking = split in ("tracking", "development")
    folder = KITTI if tracking else KITTI.parent
    prefix = "data_tracking_" if tracking else "data_object_"
    sequences = TRACKING_DEVELOPMENT if split == "development" else TRACKING_HOLDOUT
    ids = ([f"{i:04d}" for i in sequences] if tracking
           else (KITTI / (split + ".txt")).read_text().split())
    with ZipFile(folder / (prefix + "label_2.zip")) as labels, \
            ZipFile(folder / (prefix + "calib.zip")) as calibration:
        for name in ids:
            lines = calibration.read(f"training/calib/{name}.txt").decode().splitlines()
            p2 = next(row.split()[1:] for row in lines if row.startswith("P2:"))
            focal = float(p2[0]), float(p2[5])
            label_folder = "label_02" if tracking else "label_2"
            rows = {}
            for line in labels.read(f"training/{label_folder}/{name}.txt").decode().splitlines():
                values = line.split()
                if tracking:
                    frame, track = int(values[0]), int(values[1])
                    values = values[2:]
                else:
                    frame, track = 0, -1
                category = KITTI_CLASSES.get(values[0])
                if category is None:
                    continue
                coords = list(map(float, values[4:8]))
                width, length = float(values[9]), float(values[10])
                z, yaw = float(values[13]), float(values[14])
                half_extent = (abs(math.sin(yaw))*length + abs(math.cos(yaw))*width) / 2
                rows.setdefault(frame, []).append([category, *coords, z, float(values[1]),
                                                    int(values[2]), track, z - half_extent])
            if tracking:
                for file in sorted((KITTI / "tracking" / name).glob("*.png")):
                    yield file, focal, rows.get(int(file.stem), [])
            else:
                yield KITTI / "object" / (name + ".png"), focal, rows.get(0, [])


def prepare_local():
    """Add person pseudo-labels to the six-class training split only."""
    from evaluate_range import session
    from train_range_head import read_sample, samples

    predict = session("person_only_320")
    folder = DATA / "local"
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {}
    with ZipFile(ROOT.parent / "后方来车.zip") as z:
        for index, name in enumerate(samples(z, "train")):
            image, originals = read_sample(z, name)
            result = predict(image)[0].T
            keep = result[result[:, 4] >= 0.35]
            boxes = keep[:, :4].copy()
            boxes[:, :2] -= boxes[:, 2:] / 2
            indices = cv2.dnn.NMSBoxes(boxes.tolist(), keep[:, 4].tolist(), 0.35, 0.55)
            rows = originals.tolist()
            for i in indices:
                x, y, w, h = boxes[i]
                x1, y1, x2, y2 = np.clip([x, y, x+w, y+h], 0, 320) / 320
                if x2 - x1 > 0.01 and y2 - y1 > 0.025:
                    rows.append([6, float((x1+x2)/2), float((y1+y2)/2), float(x2-x1), float(y2-y1)])
            filename = f"{index:05d}.npy"
            np.save(folder / filename, image)
            manifest[filename] = rows
            if index % 1000 == 0:
                print("local", index, flush=True)
    (folder / "labels.json").write_text(json.dumps(manifest), encoding="utf8")
    print("local", len(manifest), "person boxes", sum(r[0] == 6 for v in manifest.values() for r in v))


def prepare_kitti():
    folder = DATA / "kitti"
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for path, _, labels in kitti_frames("train"):
        image = read_rgb(path)
        height, width = image.shape[:2]
        rows = []
        for cls, x1, y1, x2, y2, z, trunc, occ, _, _ in labels:
            if z <= 0 or trunc > 0.65 or occ == 3:
                continue
            rows.append([cls, (x1+x2)/(2*width), (y1+y2)/(2*height),
                         (x2-x1)/width, (y2-y1)/height])
        filename = path.stem + ".npy"
        np.save(folder / filename, cv2.resize(image, (320, 320)))
        manifest[filename] = rows
    (folder / "labels.json").write_text(json.dumps(manifest), encoding="utf8")
    print("KITTI", len(manifest), "boxes", sum(map(len, manifest.values())))


def coco_labels(split):
    with ZipFile(COCO / "annotations_trainval2017.zip") as z:
        label_split = "train2017" if split == "extra" else split
        with z.open("annotations/instances_" + label_split + ".json") as stream:
            data = json.load(stream)
    files = {int(p.stem) for p in (COCO / split).glob("*.jpg")}
    result = {key: [] for key in sorted(files)}
    for ann in data["annotations"]:
        key = ann["image_id"]
        cls = COCO_CLASSES.get(ann["category_id"])
        if key in result and cls is not None and not ann["iscrowd"]:
            x, y, w, h = ann["bbox"]
            result[key].append([cls, x, y, x+w, y+h])
    return result


def prepare_coco(extra=False):
    folder = DATA / ("extra" if extra else "coco")
    folder.mkdir(parents=True, exist_ok=True)
    split = "extra" if extra else "train2017"
    labels = coco_labels(split)
    if len(labels) != 14000:
        raise ValueError("Incomplete COCO training download")
    if extra and any((COCO / "train2017" / f"{i:012d}.jpg").exists() for i in labels):
        raise ValueError("Duplicate training images")
    manifest = {}
    for key, targets in labels.items():
        # Include a small fraction of true background images for precision.
        if not targets and (not extra or key % 5 != 0):
            continue
        image = read_rgb(COCO / split / f"{key:012d}.jpg")
        height, width = image.shape[:2]
        rows = [[cls, (x1+x2)/(2*width), (y1+y2)/(2*height), (x2-x1)/width, (y2-y1)/height]
                for cls, x1, y1, x2, y2 in targets]
        filename = f"{key:012d}.npy"
        np.save(folder / filename, cv2.resize(image, (320, 320)))
        manifest[filename] = rows
    (folder / "labels.json").write_text(json.dumps(manifest), encoding="utf8")
    print("COCO", len(manifest), "boxes", sum(map(len, manifest.values())))


def prepare_resolution(size, dataset):
    """Resample directly from original files while keeping the normalized labels."""
    from train_range_head import samples
    import shutil
    source = DATA / dataset
    target = ROOT / f"tmp/road_inputs_{size}" / dataset
    target.mkdir(parents=True, exist_ok=True)
    labels = json.loads((source / "labels.json").read_bytes())

    def store(filename, image):
        if filename not in labels:
            raise ValueError(filename)
        np.save(target / filename, cv2.resize(image, (size, size)))

    if dataset == "local":
        with ZipFile(ROOT.parent / "后方来车.zip") as z:
            for i, name in enumerate(samples(z, "train")):
                bgr = cv2.imdecode(np.frombuffer(z.read(name), np.uint8), cv2.IMREAD_COLOR)
                store(f"{i:05d}.npy", cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
    else:
        for filename in labels:
            key = Path(filename).stem
            if dataset == "kitti":
                path = KITTI / "object" / (key + ".png")
            else:
                path = COCO / ("train2017" if dataset == "coco" else "extra") / (key + ".jpg")
            store(filename, read_rgb(path))
    if any(not (target / f).is_file() for f in labels):
        raise ValueError(f"Incomplete {dataset} at {size}")
    shutil.copyfile(source / "labels.json", target / "labels.json")
    print(dataset, size, len(labels), flush=True)


if __name__ == "__main__":
    cv2.setNumThreads(1)
    methods = {"local": prepare_local, "kitti": prepare_kitti, "coco": prepare_coco,
               "extra": lambda: prepare_coco(True)}
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", nargs="+", choices=methods)
    parser.add_argument("--size", type=int, choices=(320, 384), default=320)
    args = parser.parse_args()
    for dataset in args.datasets:
        if args.size == 320:
            methods[dataset]()
        else:
            prepare_resolution(args.size, dataset)
