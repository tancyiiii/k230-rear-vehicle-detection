"""Audit training sources and the explicitly held-out video sequences."""

import hashlib
import json
from collections import Counter
from zipfile import ZipFile

from road_data import DATA, KITTI, LABELS, ROOT, TRACKING_HOLDOUT


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def audit():
    result = {}
    with ZipFile(ROOT.parent / "后方来车.zip") as source:
        hashes = {split: [r.CRC for r in source.infolist()
                          if "/train/" + split + "/images/" in r.filename
                          and r.filename.lower().endswith(".jpg")]
                  for split in ("train", "valid", "test")}
        result["original"] = dict(images={k: len(v) for k, v in hashes.items()},
                                  overlap_crc32={k: len(set(hashes[k]).intersection(hashes["train"]))
                                                 for k in ("valid", "test")})
    result["detection_training"] = {}
    for name in ("local", "kitti", "coco", "extra"):
        path = DATA / name / "labels.json"
        rows = json.loads(path.read_bytes())
        counts = Counter(LABELS[int(row[0])] for boxes in rows.values() for row in boxes)
        if any(not (path.parent / key).exists() for key in rows):
            raise ValueError(f"Missing images from {name}")
        result["detection_training"][name] = dict(images=len(rows), boxes=sum(counts.values()),
                                                  backgrounds=sum(not group for group in rows.values()),
                                                  per_class=counts, manifest_sha256=digest(path))
    folder = ROOT / "tmp/av2"
    train = set(json.loads((folder / "train.json").read_bytes()))
    val = set(json.loads((folder / "val.json").read_bytes()))
    if train & val:
        raise ValueError("Overlapping Argoverse logs")
    for split, split_ids in (("train", train), ("val", val)):
        records = json.loads((folder / f"{split}_expanded.json").read_bytes())
        full = json.loads((folder / f"{split}_observations.json").read_bytes())
        views = json.loads((folder / f"{split}_views.json").read_bytes())
        if any(row["log"] not in split_ids for row in records + full + views):
            raise ValueError(f"Check Argoverse split {split}")
        result["av2_" + split] = dict(logs=len(split_ids), projections=len(full),
                                      selected_view_targets=len(views), projected_boxes=len(records),
                                      images=len({row["image"] for row in views}))
    splits = {}
    for split in ("train", "val"):
        path = KITTI / f"{split}.txt"
        splits[split] = {digest(KITTI / "object" / (name + ".png")) for name in path.read_text().split()}
        result["object_" + split] = dict(unique_sha256=len(splits[split]), split_sha256=digest(path))
    if splits["train"] & splits["val"]:
        raise ValueError("Object split leakage")
    tracking = {}
    for folder in sorted((KITTI / "tracking").iterdir()):
        if not folder.is_dir():
            continue
        frames = [digest(p) for p in sorted(folder.glob("*.png"))]
        count = {name: sum(f in values for f in frames) for name, values in splits.items()}
        held = int(folder.name) in TRACKING_HOLDOUT
        if held and count["train"]:
            raise ValueError("Video contains training frames: " + folder.name)
        tracking[folder.name] = dict(frames=len(frames), overlap_sha256=count, held_out=held)
        print(folder.name, len(frames), count, flush=True)
    if sum(s["frames"] for s in tracking.values() if s["held_out"]) != 4223:
        raise ValueError("Wrong video frame count")
    result["tracking"] = tracking
    return result


if __name__ == "__main__":
    report = ROOT / "reports/road_sources.json"
    report.parent.mkdir(exist_ok=True)
    report.write_text(json.dumps(audit(), indent=2) + "\n", encoding="utf8")
