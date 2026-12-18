"""Retrieve selected Argoverse 2 images corresponding to projected cuboids."""

import argparse
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlencode
import xml.etree.ElementTree as ET

import numpy as np

from road_dimensions import BASE, FOLDER, fetch, save
from road_data import read_rgb

VISIBLE_CLASSES = {"BUS": 0, "SCHOOL_BUS": 0, "MOTORCYCLE": 3, "MOTORCYCLIST": 3,
                   "REGULAR_VEHICLE": 1, "PEDESTRIAN": 6, "BOX_TRUCK": 5, "TRUCK": 5}


def collect(split, workers):
    rows = json.loads((FOLDER / f"{split}_observations.json").read_bytes())
    groups = defaultdict(list)
    for row in rows:
        groups[row["log"], row["camera"]].append(row)

    def get(group):
        (log, camera), targets = group
        prefix = f"datasets/av2/sensor/{split}/{log}/sensors/cameras/{camera}/"
        index = FOLDER / log / camera / "images.json"
        if not index.exists():
            query = urlencode({"list-type": "2", "prefix": prefix})
            listing = ET.fromstring(fetch(BASE + "?" + query))
            keys = [item.findtext("{*}Key") for item in listing.findall("{*}Contents")]
            if not keys or listing.findtext("{*}IsTruncated") != "false":
                raise ValueError(f"Unexpected image list for {prefix}")
            images = {int(Path(key).stem): key for key in keys if key.endswith(".jpg")}
            save(index, json.dumps(images).encode())
        images = json.loads(index.read_bytes())
        for row in targets:
            closest = min(images, key=lambda key: abs(int(key) - row["time"]))
            if abs(int(closest) - row["time"]) > 25_000_000:
                continue
            image = index.parent / (str(int(closest)) + ".jpg")
            if not image.is_file():
                key = images[closest]
                if not key.startswith(prefix):
                    raise ValueError(key)
                save(image, fetch(BASE + key))
            rgb = read_rgb(image)
            if rgb.shape[:2] not in ((1550, 2048), (2048, 1550)):
                raise ValueError(image)
            row["image"] = image.relative_to(FOLDER).as_posix()
            row["camera_time"] = int(closest)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, _ in enumerate(pool.map(get, groups.items()), 1):
            if i % 50 == 0:
                print(i, "/", len(groups), "camera groups", flush=True)
    rows = [r for r in rows if "image" in r]
    print(len(rows), "targets", len({r["image"] for r in rows}), "images")
    save(FOLDER / f"{split}_views.json", json.dumps(rows, allow_nan=False).encode())


def expand(split):
    """Project all supported cuboids at the selected camera timestamps."""
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.feather as feather
    from av2_range import project_log

    chosen = defaultdict(dict)
    for row in json.loads((FOLDER / f"{split}_views.json").read_bytes()):
        chosen[row["log"]][row["time"], row["camera"]] = (row["image"], row["camera_time"])
    expanded = []
    for log, frames in chosen.items():
        data = feather.read_table(FOLDER / log / "annotations.feather")
        mask = pc.and_(pc.is_in(data["category"], value_set=pa.array(list(VISIBLE_CLASSES))),
                       pc.greater_equal(data["num_interior_pts"], 10))
        times = pa.array(sorted({t for t, _ in frames}))
        subset = data.filter(pc.and_(mask, pc.is_in(data["timestamp_ns"], value_set=times)))
        if not len(subset):
            continue
        for row in project_log(log, subset):
            if (row["time"], row["camera"]) in frames:
                row["image"], row["camera_time"] = frames[row["time"], row["camera"]]
                expanded.append(row)
    save(FOLDER / f"{split}_expanded.json", json.dumps(expanded, allow_nan=False).encode())
    from collections import Counter
    print(split, len(chosen), "logs", Counter(row["category"] for row in expanded))


def detection_rows(split, candidate, expanded=False, size=320):
    import cv2
    from evaluate_road import combined_detector, match, session
    infer = session(candidate)
    app = combined_detector(size)
    frames = defaultdict(list)
    suffix = "expanded" if expanded else "views"
    for row in json.loads((FOLDER / f"{split}_{suffix}.json").read_bytes()):
        frames[row["image"]].append(row)
    for image, targets in frames.items():
        rgb = read_rgb(FOLDER / image)
        sy, sx = size/rgb.shape[0], size/rgb.shape[1]
        boxes = app.postprocess([infer(cv2.resize(rgb, (size, size)))])
        truth = [[VISIBLE_CLASSES[r["category"]],
                  *(np.array(r["box"]) * [sx, sy, sx, sy])] for r in targets]
        found = match(boxes, truth)
        for i, row in enumerate(targets):
            yield row, truth[i][0], found.get(i), row["fx"]*sx, row["fy"]*sy


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", choices=("train", "val"), default="val")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--expand", action="store_true")
    args = parser.parse_args()
    if args.expand:
        expand(args.split)
    else:
        collect(args.split, args.workers)
