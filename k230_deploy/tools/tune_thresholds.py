"""Find validation operating points before checking the held-out test set."""

import argparse
import json
from pathlib import Path

import numpy as np


def metrics(rows):
    total, predictions, hits = rows
    return [round(float(v), 5) for v in (hits/max(1, predictions), hits/max(1, total),
                                         2*hits/max(1, total+predictions))]


def choose(sweep):
    # Counters come from thresholding the post-NMS array. Always check the
    # selected vector with actual pre-NMS thresholds before choosing a model.
    levels = np.asarray(sweep["levels"])
    a = np.asarray(sweep["counts"])
    top = {}
    # Penalise false positives more for classes with few vehicle examples.
    minimum = np.array([0.35, 0.25, 0.25, 0.20, 0.30, 0.40])
    for weights in np.arange(0.3, 2.51, 0.025):
        vehicle = a[0, :6]
        n, p, h = np.moveaxis(vehicle, 2, 0)
        utility = h - weights*(p-h)
        utility[levels[None, :] < minimum[:, None]] = -np.inf
        indices = utility.argmax(axis=1)
        scores = metrics(vehicle[np.arange(6), indices].sum(axis=0))
        for goal in (0.86, 0.88, 0.89, 0.90, 0.91):
            if scores[0] >= goal and (goal not in top or scores[2] > top[goal]["metrics"][2]):
                top[goal] = dict(thresholds=levels[indices].tolist(), metrics=scores)
    people = a[1, 6]
    person = {}
    for i, threshold in enumerate(levels):
        stats = metrics(people[i])
        for goal in (0.70, 0.75, 0.78, 0.80, 0.81):
            if stats[0] >= goal and (goal not in person or stats[2] > person[goal]["metrics"][2]):
                person[goal] = dict(threshold=float(threshold), metrics=stats)
    return dict(vehicle=top, person=person)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    args = parser.parse_args()
    print(json.dumps(choose(json.loads(args.file.read_bytes())), indent=2))
