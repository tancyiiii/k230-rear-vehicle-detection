"""Project Argoverse 2 cuboids for bus and motorcycle range supervision.

Argoverse 2 Sensor, Wilson et al., CC BY-NC-SA 4.0. Use training logs to fit
parameters. The separate validation logs are for reporting only.
"""

import argparse
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import product

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.feather as feather
from scipy.spatial.transform import Rotation

from road_dimensions import BASE, FOLDER, fetch, save


TARGETS = ("BUS", "SCHOOL_BUS", "MOTORCYCLE", "MOTORCYCLIST")
UNIT = np.array(list(product((-0.5, 0.5), repeat=3)))


def selected_rows(log):
    table = feather.read_table(FOLDER / log / "annotations.feather", use_threads=False)
    subset = table.filter(pc.and_(pc.is_in(table["category"], value_set=pa.array(TARGETS)),
                                  pc.greater_equal(table["num_interior_pts"], 10)))
    return subset


def calibration(split, workers):
    logs = json.loads((FOLDER / (split + ".json")).read_bytes())

    def get(log):
        if not len(selected_rows(log)):
            return
        for name in ("intrinsics.feather", "egovehicle_SE3_sensor.feather"):
            dest = FOLDER / log / "calibration" / name
            if not dest.exists():
                save(dest, fetch(BASE + f"datasets/av2/sensor/{split}/{log}/calibration/{name}"))
            feather.read_table(dest, use_threads=False).validate(full=True)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for i, _ in enumerate(pool.map(get, logs), 1):
            if i % 100 == 0:
                print(split, i, "calibrations checked", flush=True)


def coordinates(table, keys):
    return np.column_stack([table[key].to_numpy() for key in keys])


def project_log(log, data):
    folder = FOLDER / log / "calibration"
    cameras = feather.read_table(folder / "intrinsics.feather").to_pylist()
    transforms = {row["sensor_name"]: row for row in
                  feather.read_table(folder / "egovehicle_SE3_sensor.feather").to_pylist()}
    sizes = coordinates(data, ("length_m", "width_m", "height_m"))
    centres = coordinates(data, ("tx_m", "ty_m", "tz_m"))
    rotations = Rotation.from_quat(coordinates(data, ("qx", "qy", "qz", "qw"))).as_matrix()
    points = (UNIT * sizes[:, None, :]) @ rotations.transpose(0, 2, 1) + centres[:, None, :]
    ids = data["track_uuid"].to_pylist()
    categories = data["category"].to_pylist()
    stamps = data["timestamp_ns"].to_pylist()
    counts = data["num_interior_pts"].to_pylist()
    for camera in cameras:
        name = camera["sensor_name"]
        if not name.startswith("ring_"):
            continue
        t = transforms[name]
        rotation = Rotation.from_quat([t[k] for k in ("qx", "qy", "qz", "qw")]).as_matrix()
        translation = np.array([t[k] for k in ("tx_m", "ty_m", "tz_m")])
        xyz = (points-translation) @ rotation
        near, z = xyz[:, :, 2].min(axis=1), xyz[:, :, 2].mean(axis=1)
        fx, fy = camera["fx_px"], camera["fy_px"]
        uv = xyz[:, :, :2] / xyz[:, :, 2:].clip(min=0.01) * [fx, fy] + [camera["cx_px"], camera["cy_px"]]
        left, top = uv.min(axis=1).T
        right, bottom = uv.max(axis=1).T
        keep = ((near >= 2) & (z >= 3) & (z <= 50) & (left > 0) & (top > 0)
                & (right < camera["width_px"]) & (bottom < camera["height_px"]))
        for i in np.flatnonzero(keep):
            yield dict(log=log, track=ids[i], category=categories[i], camera=name, time=stamps[i],
                       points=counts[i], fx=fx, fy=fy, near=near[i], z=z[i],
                       box=[left[i], top[i], right[i], bottom[i]])


def observations(split):
    logs = json.loads((FOLDER / (split + ".json")).read_bytes())
    by_track = defaultdict(list)
    for log in logs:
        data = selected_rows(log)
        if len(data):
            for row in project_log(log, data):
                by_track[log, row["track"]].append(row)
    # Limit correlated observations, sampling the near, middle and far views.
    result = []
    for rows in by_track.values():
        rows.sort(key=lambda row: row["near"])
        for i in np.linspace(0, len(rows)-1, min(3, len(rows))).round().astype(int):
            result.append(rows[i])
    save(FOLDER / f"{split}_observations.json", json.dumps(result, allow_nan=False).encode())
    for category in TARGETS:
        group = [row for row in result if row["category"] == category]
        print(category, len(group), "views from", len({r["track"] for r in group}), "tracks")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--split", choices=("train", "val"), default="train")
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    if args.download:
        calibration(args.split, args.workers)
    observations(args.split)
