"""Load the public nuScenes mini rear camera for external evaluation only.

The dataset is subject to https://www.nuscenes.org/terms-of-use .
Do not include any images in the deployment archive.
"""

import hashlib
import json
import tarfile
from concurrent.futures import ThreadPoolExecutor
from itertools import product
from pathlib import Path

import numpy as np
from scipy.spatial.transform import Rotation

from fetch_road_data import fetch, save
from road_data import ROOT


FOLDER = ROOT / "tmp/nuscenes_mini"
URL = "https://motional-nuscenes.s3.amazonaws.com/public/v1.0/v1.0-mini.tgz"
SIZE = 4168148189
ETAG = "b62e28f60d4229ec0e76def01e84dc5f-497"


def download(workers):
    """Resume, verify AWS multipart ETag, then extract only the required files."""
    FOLDER.mkdir(exist_ok=True, parents=True)
    archive = FOLDER / "v1.0-mini.tgz"
    chunk = 8 * 1024 ** 2
    if not archive.exists():
        def part(start):
            path = FOLDER / f"part_{start}"
            end = min(SIZE, start + chunk)
            if not path.exists() or path.stat().st_size != end-start:
                save(path, fetch(URL, start, end))
            return path

        with ThreadPoolExecutor(max_workers=workers) as pool:
            pieces = []
            for i, path in enumerate(pool.map(part, range(0, SIZE, chunk)), 1):
                pieces.append(path)
                if i % 20 == 0:
                    print(i, "of 497 parts", flush=True)
        digest = hashlib.md5()
        tmp = archive.with_suffix(".tmp")
        with tmp.open("wb") as out:
            for path in pieces:
                data = path.read_bytes()
                digest.update(hashlib.md5(data).digest())
                out.write(data)
        if f"{digest.hexdigest()}-{len(pieces)}" != ETAG:
            raise ValueError("Check nuScenes mini S3 ETag")
        tmp.replace(archive)
        for path in pieces:
            path.unlink()
    if archive.stat().st_size != SIZE:
        raise ValueError("Incomplete mini archive")
    with tarfile.open(archive, "r|gz") as source:
        for member in source:
            path = Path(member.name)
            if not member.isfile() or path.is_absolute() or ".." in path.parts or path.drive:
                continue
            if ((path.parts[:-1] == ("v1.0-mini",) and path.suffix == ".json")
                    or (path.parts[:-1] == ("samples", "CAM_BACK") and path.suffix == ".jpg")):
                save(FOLDER / path, source.extractfile(member).read())
    print("Extracted", len(list((FOLDER / "samples/CAM_BACK").glob("*.jpg"))), "rear images")


def rotation(record):
    w, x, y, z = record["rotation"]
    return Rotation.from_quat([x, y, z, w]).as_matrix()


def rear_frames():
    """Project the eight corners of annotated cuboids into the rear camera."""
    def table(name):
        rows = json.loads((FOLDER / "v1.0-mini" / (name + ".json")).read_text(encoding="utf8"))
        return {r["token"]: r for r in rows}

    categories = table("category")
    classes = {i: categories[r["category_token"]]["name"] for i, r in table("instance").items()}
    poses = table("ego_pose")
    sensors = table("calibrated_sensor")
    annotations = {}
    for ann in table("sample_annotation").values():
        annotations.setdefault(ann["sample_token"], []).append(ann)
    corners = np.array(list(product((-0.5, 0.5), repeat=3)))
    for data in table("sample_data").values():
        if not data["is_key_frame"] or not data["filename"].startswith("samples/CAM_BACK/"):
            continue
        pose = poses[data["ego_pose_token"]]
        sensor = sensors[data["calibrated_sensor_token"]]
        intrinsics = np.array(sensor["camera_intrinsic"])
        image = FOLDER / data["filename"]
        if not image.is_file():
            raise FileNotFoundError(image)
        targets = []
        for ann in annotations.get(data["sample_token"], []):
            name = classes[ann["instance_token"]]
            if name == "vehicle.car":
                cls = 1
            elif name in ("human.pedestrian.adult", "human.pedestrian.construction_worker",
                          "human.pedestrian.police_officer", "human.pedestrian.child"):
                cls = 6
            elif name == "vehicle.truck":
                cls = 5
            else:
                continue
            if int(ann["visibility_token"] or 0) < 3:
                continue
            width, length, height = ann["size"]
            # nuScenes quaternions rotate local points to global coordinates.
            # Row vectors therefore use R.T forward and R for its inverse.
            world = (corners * [length, width, height]) @ rotation(ann).T + ann["translation"]
            ego = (world - pose["translation"]) @ rotation(pose)
            camera = (ego - sensor["translation"]) @ rotation(sensor)
            near = camera[:, 2].min()
            z = camera[:, 2].mean()
            if near <= 0 or not 3 <= z <= 50:
                continue
            uv = camera @ intrinsics.T
            xy = uv[:, :2] / uv[:, 2:]
            x1, y1 = xy.min(axis=0)
            x2, y2 = xy.max(axis=0)
            if x1 < 0 or y1 < 0 or x2 > data["width"] or y2 > data["height"]:
                continue
            targets.append([cls, x1, y1, x2, y2, z, 0, 0, -1, near])
        yield image, (intrinsics[0, 0], intrinsics[1, 1]), targets


if __name__ == "__main__":
    import argparse
    from collections import Counter
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--workers", type=int, default=5)
    args = parser.parse_args()
    if args.download:
        download(args.workers)
    frames = list(rear_frames())
    print(len(frames), "rear camera keyframes", Counter(row[0] for _, _, rows in frames for row in rows))
