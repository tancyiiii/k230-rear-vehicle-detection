"""Fetch KITTI colour training frames, labels, P2 calibration and split lists.

KITTI (Geiger, Lenz, Urtasun et al.) is distributed under CC BY-NC-SA 3.0.
See https://www.cvlibs.net/datasets/kitti/ for terms and citations.
"""

import argparse
import hashlib
import io
import os
import time
import zipfile
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests


CACHE = Path(__file__).resolve().parents[1] / "tmp" / "kitti_online"
KITTI = "https://s3.eu-central-1.amazonaws.com/avg-kitti/"
SPLITS = "https://raw.githubusercontent.com/open-mmlab/OpenPCDet/master/data/kitti/ImageSets/"


def fetch(url, start=None, end=None):
    headers = {"Accept-Encoding": "identity"}
    if start is not None:
        headers["Range"] = f"bytes={start}-{end - 1}"
    for attempt in range(6):
        try:
            with requests.get(url, headers=headers, timeout=(15, 90), stream=True) as response:
                response.raise_for_status()
                if start is not None:
                    expected = f"bytes {start}-{end - 1}/"
                    if not response.headers.get("Content-Range", "").startswith(expected):
                        raise OSError("Unexpected HTTP range")
                data = response.content
                if start is not None and len(data) != end - start:
                    raise OSError("Incomplete HTTP range")
                return data
        except (requests.RequestException, OSError):
            if attempt == 5:
                raise
            time.sleep(2 ** attempt)


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


class Window(io.BytesIO):
    """Address a downloaded byte range by its absolute offset in the ZIP."""

    def __init__(self, data, offset):
        super().__init__(data)
        self.offset = offset

    def tell(self):
        return super().tell() + self.offset

    def seek(self, pos, whence=os.SEEK_SET):
        if whence == os.SEEK_SET:
            pos -= self.offset
        return super().seek(pos, whence) + self.offset


def fetch_segments(url, path, length, workers):
    """Resume downloads in bounded chunks and verify before publishing."""
    step = 8 * 1024 * 1024
    starts = list(range(0, length, step))

    def part(start):
        segment = path.with_name(path.name + "." + str(start))
        end = min(start + step, length)
        if not segment.exists() or segment.stat().st_size != end - start:
            save(segment, fetch(url, start, end))
        return segment

    with ThreadPoolExecutor(max_workers=workers) as pool:
        segments = list(pool.map(part, starts))
    tmp = path.with_suffix(".tmp")
    with tmp.open("wb") as dest:
        for segment in segments:
            dest.write(segment.read_bytes())
    with zipfile.ZipFile(tmp) as archive:
        if archive.testzip() is not None:
            raise ValueError(path.name)
    tmp.replace(path)
    for segment in segments:
        segment.unlink()


def coco(workers):
    # A fixed archive-order training sample for person and vehicle transfer.
    base = "https://s3.amazonaws.com/images.cocodataset.org/"
    folder = CACHE.parent / "coco_road"
    folder.mkdir(parents=True, exist_ok=True)
    annotations_zip = folder / "annotations_trainval2017.zip"
    if not annotations_zip.exists():
        fetch_segments(base + "annotations/" + annotations_zip.name,
                       annotations_zip, 252907541, workers)
    with annotations_zip.open("rb") as file:
        if hashlib.file_digest(file, "md5").hexdigest() != "f4bbac642086de4f52a3fdda2de5fa2c":
            raise ValueError("COCO annotation checksum mismatch")
    for split, length, count, directory_size in (
        ("train2017", 19336861798, 14000, 14_000_000),
        ("val2017", 815585330, 5000, 800_000),
    ):
        image_groups(base + "zips/" + split + ".zip", length, directory_size, split + "/",
                     folder / split, count, workers)


def supplemental_coco(workers):
    """A disjoint second slice for improving generalisation beyond the initial set."""
    url = "https://s3.amazonaws.com/images.cocodataset.org/zips/train2017.zip"
    image_groups(url, 19336861798, 14_000_000, "train2017/",
                 CACHE.parent / "coco_road/extra", 14000, workers, skip=14000)


def frames(kind, workers):
    url = KITTI + f"data_{kind}_image_2.zip"
    head = requests.head(url, timeout=30)
    head.raise_for_status()
    size = int(head.headers["Content-Length"])
    image_groups(url, size, 3_000_000, "training/image_2/" if kind == "object" else "training/image_02/",
                 CACHE / kind, {"object": 7481, "tracking": 8008}[kind], workers)


def image_groups(url, size, directory_size, prefix, destination, count, workers, skip=0):
    start = size - directory_size
    # ZIP64 central directory is at the end. Only request the labelled part.
    with zipfile.ZipFile(Window(fetch(url, start, size), start)) as index:
        entries = sorted(index.infolist(), key=lambda info: info.header_offset)
        images = []
        for i, info in enumerate(entries):
            if info.filename.startswith(prefix) and info.filename.endswith((".png", ".jpg")):
                if skip:
                    skip -= 1
                    continue
                relative = Path(info.filename[len(prefix):])
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError(info.filename)
                end = entries[i+1].header_offset if i+1 < len(entries) else index.start_dir
                images.append((info, end, destination / relative))
                if len(images) == count:
                    break
        if len(images) != count:
            raise ValueError("Unexpected archive layout")

        def load_group(group):
            pending = [(info, end, path) for info, end, path in group
                       if not path.exists() or zlib.crc32(path.read_bytes()) != info.CRC]
            if not pending:
                return
            first = pending[0][0].header_offset
            data = Window(fetch(url, first, pending[-1][1]), first)
            # Check each stored image against the central directory CRC.
            for info, _, path in pending:
                data.seek(info.header_offset)
                header = data.read(30)
                if header[:4] != b"PK\x03\x04" or info.compress_type != zipfile.ZIP_STORED:
                    raise ValueError(info.filename)
                data.seek(int.from_bytes(header[26:28], "little") +
                          int.from_bytes(header[28:30], "little"), os.SEEK_CUR)
                image = data.read(info.file_size)
                if zlib.crc32(image) != info.CRC:
                    raise ValueError(f"Bad CRC for {info.filename}")
                save(path, image)

        step = 80 if images[0][2].suffix == ".jpg" else 20
        groups = [images[i:i + step] for i in range(0, len(images), step)]
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for i, _ in enumerate(pool.map(load_group, groups), 1):
                if i % 10 == 0 or i == len(groups):
                    print(destination.name, min(i * step, len(images)), "/", len(images), flush=True)


def annotations():
    for kind in ("object", "tracking"):
        for name in ("label_2", "calib"):
            filename = f"data_{kind}_{name}.zip"
            path = (CACHE.parent if kind == "object" else CACHE) / filename
            if not path.is_file():
                save(path, fetch(KITTI + filename))
            with zipfile.ZipFile(path) as archive:
                if archive.testzip() is not None:
                    raise ValueError(f"Bad label CRC in {path}")
    for split, count in (("train", 3712), ("val", 3769)):
        path = CACHE / (split + ".txt")
        if not path.is_file():
            save(path, fetch(SPLITS + path.name))
        if len(set(path.read_text().split())) != count:
            raise ValueError(f"Check split in {path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--images", nargs="*", choices=("object", "tracking", "coco", "extra"),
                        default=["object", "tracking"])
    args = parser.parse_args()
    annotations()
    for dataset in args.images:
        if dataset == "coco":
            coco(args.workers)
        elif dataset == "extra":
            supplemental_coco(args.workers)
        else:
            frames(dataset, args.workers)
