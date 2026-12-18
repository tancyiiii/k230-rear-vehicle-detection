"""Estimate resized-image focal lengths from a fronto-parallel flat target.

CSV columns: distance_m,width_m,height_m,width_px,height_px. Use the actual AI
channel, not the 800x480 preview. The target must be perpendicular to the
optical axis and the measured distance is its axial depth, not the slant range.
"""

import argparse
import csv
import math
import statistics
from pathlib import Path


COLUMNS = ("distance_m", "width_m", "height_m", "width_px", "height_px")


def estimate(rows, size=320):
    pairs = []
    for i, row in enumerate(rows, 2):
        z, width, height, w, h = (float(row[k]) for k in COLUMNS)
        if not all(math.isfinite(v) and v > 0 for v in (z, width, height, w, h)) or max(w, h) >= size:
            raise ValueError(f"Check row {i}. Use positive values and unclipped {size}x{size} AI boxes.")
        pairs.append((w*z/width, h*z/height))
    if not pairs:
        raise ValueError("No calibration rows")
    fx, fy = [statistics.median(axis) for axis in zip(*pairs)]
    scatter = [max(abs(x/fx-1), abs(y/fy-1)) for x, y in pairs]
    return fx, fy, scatter


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("measurements", type=Path)
    parser.add_argument("--size", type=int, choices=(320, 384), default=320)
    args = parser.parse_args()
    with args.measurements.open(encoding="utf-8-sig", newline="") as stream:
        fx, fy, scatter = estimate(csv.DictReader(stream), args.size)
    print(f"FOCAL_X_PX = {fx:.5f}\nFOCAL_Y_PX = {fy:.5f}")
    print(f"{len(scatter)} observations, median consistency error {statistics.median(scatter):.1%}, "
          f"maximum {max(scatter):.1%}")
    if len(scatter) < 3 or max(scatter) > 0.05:
        print("Check alignment, distance, crop and distortion before using these estimates.")


if __name__ == "__main__":
    main()
