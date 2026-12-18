"""Read and deduplicate public Argoverse 2 boxes for vehicle size checks.

Only sensor annotations are used. No Argoverse images or point clouds are needed.
https://www.argoverse.org/av2.html (CC BY-NC-SA 4.0)
"""

import argparse
import hashlib
import json
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode

import numpy as np
import pyarrow.feather as feather

from fetch_road_data import fetch, save
from road_data import ROOT


BASE = "https://argoverse.s3.us-east-1.amazonaws.com/"
FOLDER = ROOT / "tmp/av2"
CLASSES = ("REGULAR_VEHICLE", "BUS", "SCHOOL_BUS", "BOX_TRUCK", "TRUCK",
           "MOTORCYCLE", "MOTORCYCLIST", "PEDESTRIAN", "LARGE_VEHICLE")


def download(split, workers):
    prefix = f"datasets/av2/sensor/{split}/"
    query = urlencode({"list-type": "2", "prefix": prefix, "delimiter": "/"})
    index = ET.fromstring(fetch(BASE + "?" + query))
    logs = sorted(item.findtext("{*}Prefix") for item in index.findall("{*}CommonPrefixes"))
    expected = 700 if split == "train" else 150
    if len(logs) != expected:
        raise ValueError(f"Expected {expected} AV2 logs, found {len(logs)}")

    def get_annotations(log):
        name = log.split("/")[-2]
        if len(name) != 36 or any(c not in "0123456789abcdef-" for c in name):
            raise ValueError(name)
        path = FOLDER / name / "annotations.feather"
        if not path.exists():
            save(path, fetch(BASE + log + "annotations.feather"))
        # Parse the whole file to catch truncation before saving the manifest.
        feather.read_table(path, memory_map=True, use_threads=False).validate(full=True)
        return name, hashlib.sha256(path.read_bytes()).hexdigest()

    hashes = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for name, digest in pool.map(get_annotations, logs):
            hashes[name] = digest
            if len(hashes) % 50 == 0:
                print(split, len(hashes), "logs downloaded", flush=True)
    save(FOLDER / f"{split}.json", json.dumps(hashes, indent=2).encode())


def dimensions(split):
    import pyarrow as pa
    import pyarrow.compute as pc
    tables = []
    columns = ["track_uuid", "category", "length_m", "width_m", "height_m", "num_interior_pts"]
    for log, digest in json.loads((FOLDER / f"{split}.json").read_bytes()).items():
        path = FOLDER / log / "annotations.feather"
        if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Check annotation for {log}")
        table = feather.read_table(path, columns=columns)
        table = table.filter(pc.and_(pc.is_in(table["category"], value_set=pa.array(CLASSES)),
                                     pc.greater_equal(table["num_interior_pts"], 5)))
        # Give each unique object one vote regardless of its track duration.
        groups = table.group_by(["track_uuid", "category"], use_threads=False).aggregate(
            [(column, "mean") for column in columns[2:5]])
        tables.append(groups)
    data = pa.concat_tables(tables)
    result = {}
    for category in CLASSES:
        rows = data.filter(pc.equal(data["category"], category))
        if not len(rows):
            continue
        sizes = np.column_stack([rows[key + "_mean"].to_numpy() for key in columns[2:5]])
        sizes = sizes[(sizes > 0).all(axis=1)]
        result[category] = dict(count=len(sizes),
            length_width_height_m=np.quantile(sizes, [0.1, 0.5, 0.9], axis=0).round(3).tolist())
        np.save(FOLDER / f"{split}_{category}.npy", sizes)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--split", choices=("train", "val"), default="train")
    args = parser.parse_args()
    if args.download:
        download(args.split, args.workers)
    result = dimensions(args.split)
    print(result)
    save(ROOT / "reports" / f"road_dimensions_{args.split}.json",
         (json.dumps(result, indent=2) + "\n").encode())
