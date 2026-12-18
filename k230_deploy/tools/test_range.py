"""Host-side regressions for K230 postprocessing, ranging and risk timing."""
import math
import runpy

import numpy as np

from evaluate_range import ROOT, board, detector
from calibrate_road_camera import COLUMNS, estimate


def test_focals():
    samples = [dict(zip(COLUMNS, (z, 1, 0.5, fx/z, 80/z)))
               for z, fx in [(2, 100), (4, 100), (3, 150)]]
    fx, fy, errors = estimate(samples)
    assert (fx, fy) == (100, 160) and max(errors) == 0.5
    for bad in (float("nan"), -1, 0, 320):
        try:
            estimate([dict(samples[0], width_px=bad)])
        except ValueError:
            continue
        raise AssertionError("Invalid width accepted")


def test_geometry():
    code = board()
    camera = code.RiskController(320, 320, fx=100, fy=160)
    assert math.isclose(camera.measure(1, [100, 100, 118, 124]), 10)
    assert math.isclose(camera.measure(6, [100, 100, 109, 127.2]), 10)
    assert math.isclose(camera.measure(1, [0, 100, 6, 124]), 10)
    assert math.isclose(camera.measure(1, [100, 0, 118, 8]), 10)
    for channels in (5, 84):
        output = np.zeros((1, channels, 100), np.float32)
        output[0, :5, 2] = [120, 120, 7.25, 25.5, 0.87]
        output[0, :5, 3] = [120, 120, 7.25, 25.5, 0.65]
        app = detector(code, person=True)
        for layout in (output, output.transpose(0, 2, 1)):
            boxes = app.postprocess([layout])
            assert len(boxes) == 1 and boxes[0][5] == 6
            assert boxes[0][2] - boxes[0][0] == 7.25


def test_tracking():
    code = board()
    camera = code.RiskController(320, 320, fx=100, fy=160)
    tracker = code.SimpleTracker()
    code.time.ticks_diff = lambda a, b: (a - b + 2048) % 4096 - 2048

    def step(stamp, z):
        boxes = []
        if z is not None:
            w, h = 90 / z, 120 / z
            boxes = [[160-w, 160-h, 160+w, 160+h, 0.9, 1]]
        tracks = tracker.update(boxes, stamp)
        return camera.evaluate(tracks, stamp)

    for stamp in (3900, 3970, 4050, 4120, 4210):
        distance = 15 - (stamp - 3900) * 0.005
        current, risk = step(stamp % 4096, distance)
        assert math.isclose(current[0]["distance_m"], distance)
        if stamp > 3900:
            assert math.isclose(current[0]["speed_mps"], 5)
            assert risk == 1
    assert step(550, 9)[1] == 0
    assert step(620, None) == ([], 0)
    assert step(700, 9)[1] == 0
    current, risk = step(770, 9)
    assert risk == 2
    old_id = current[0]["id"]
    current, risk = step(2000, 9)
    assert current[0]["id"] != old_id and risk == 0
    assert current[0]["speed_mps"] == 0


def test_road_model():
    code = board()
    coefficients = runpy.run_path(str(ROOT / "models/road_range.py"))["RANGE_COEFFICIENTS"]
    calibrated = code.RiskController(320, 320, fx=100, fy=160, coefficients=coefficients)
    original = code.RiskController(320, 320, fx=100, fy=160)
    box = [100, 100, 118, 124]
    for cls in (0, 2, 3):
        assert original.measure(cls, box) == calibrated.measure(cls, box)
        assert calibrated.near_offset(cls, box) == 0
    for cls in (1, 4, 5, 6):
        b, h, w, offset, danger, attention = coefficients[cls]
        assert math.isclose(calibrated.measure(cls, box), b + 160*h/24 + 100*w/18)
        assert calibrated.near_offset(cls, box) == offset
        assert 0 <= danger <= 0.18 and 0 <= attention <= 0.18
        for clipped in ([0, 100, 18, 124], [100, 296, 118, 320]):
            assert calibrated.measure(cls, clipped) == original.measure(cls, clipped)
            assert calibrated.near_offset(cls, clipped) == 0
    app = detector(code)
    app.class_map = code.ROAD_CLASS_MAP
    app.confidence_threshold = 0.20
    tensor = np.zeros((1, 11, 2100), np.float32)
    tensor[0, :4, :3] = np.float32([[160], [160], [30], [40]])
    tensor[0, 4+3, 0] = 0.87
    tensor[0, 4+6, 1] = 0.35
    tensor[0, 4+3, 2] = 0.67
    assert [item[5] for item in app.postprocess([tensor])] == [3, 6]
    # Identical dimensions in two successive frames confirm a stationary danger.
    tracker = code.SimpleTracker()
    for stamp in (0, 80):
        current, risk = calibrated.evaluate(tracker.update([box+[0.82, 1]], stamp), stamp)
        assert risk == (0 if stamp == 0 else 2)
        assert math.isclose(current[0]["center_m"] - current[0]["distance_m"], coefficients[1][3])


def test_motion():
    code = board()
    tracker = code.SimpleTracker(motion=True)
    code.time.ticks_diff = lambda a, b: (a - b + 2048) % 4096 - 2048
    def box(x, cls=1):
        return [x, 80, x+20, 120, 0.9, cls]
    first = tracker.update([box(40), box(100)], 3996)
    ids = [t["id"] for t in first]
    tracker.update([box(90), box(50)], 0)
    tracks = tracker.update([box(73), box(67)], 150)
    assert [t["id"] for t in tracks] == ids and [t["bbox"][0] for t in tracks] == [67, 73]
    tracks = tracker.update([box(87), box(53), box(53, 6)], 300)
    assert len(tracks) == 3 and [t["bbox"][0] for t in tracks] == [87, 53, 53]
    assert tracks[-1]["class_id"] == 6
    assert tracker.update([], 651) == []


def test_depth_channels():
    code = board()
    params = runpy.run_path(str(ROOT / "models/road_range.py"))["RANGE_COEFFICIENTS"]
    app = detector(code)
    app.class_map = code.ROAD_CLASS_MAP
    app.confidence_threshold = min(code.ROAD_MIN_CONFIDENCE.values())
    out = np.zeros((1, 17, 2100), np.float32)
    # Large correction outputs alone must never trigger a detection.
    out[:, 11:] = 0.999
    assert app.postprocess([out]) == []
    out[0, :4, :3] = [[100, 100, 200], [120, 120, 180], [23, 23, 12], [28, 28, 38]]
    out[0, 5, :2] = [0.91, 0.86]
    out[0, 10, 2] = 0.87
    out[0, 12, 0] = 0.25
    out[0, 16, 2] = 0.75
    results = app.postprocess([out])
    assert [row[5:] for row in results] == [[1, 0.9], [6, 1.1]]
    for motion in (False, True):
        tracker = code.SimpleTracker(motion)
        camera = code.RiskController(320, 320, coefficients=params)
        current, _ = camera.evaluate(tracker.update(results, 0), 0)
        for row, track in zip(results, current):
            expected = camera.gap(row[5], row[:4])*row[6]
            assert math.isclose(track["distance_m"], expected)
        for row in results:
            row[6] = 1.0
        assert all(t["depth_factor"] == 1.0 for t in tracker.update(results, 75))
        results = app.postprocess([out])
    clipped = [0, 90, 12, 130]
    assert camera.gap(1, clipped, 0.8) == camera.gap(1, clipped)


def test_filtered_range():
    code = board()
    code.time.ticks_diff = lambda a, b: (a - b + 2048) % 4096 - 2048
    coeff = runpy.run_path(str(ROOT / "models/road_range.py"))["RANGE_COEFFICIENTS"]
    camera = code.RiskController(320, 320, coefficients=coeff)
    for cls in (1, 6):
        track = dict(history=[], class_id=cls, risk_frames=1)
        for dt in (0, 35, 118, 192, 290, 397, 471, 505, 598, 691, 804, 913):
            truth = 19.0 - dt*0.005
            d, v = camera.smooth(track, (3900+dt) % 4096, truth)
            track.update(distance_m=d, speed_mps=v)
            assert math.isfinite(d) and math.isfinite(v)
            assert len(track["history"]) <= 2
            p, cross, q = track["covariance"]
            assert p >= 0 and q >= 0 and p*q >= cross*cross - 1e-7
        assert abs(d - truth) < 0.15 and abs(v - 5) < 0.35
        # Duplicate timestamp must not make speed singular.
        assert math.isfinite(camera.smooth(track, (3900+913) % 4096, truth)[1])
        assert camera.smooth(track, (3900+1400) % 4096, 8) == (8, 0)
        assert track["risk_frames"] == 0


if __name__ == "__main__":
    test_focals()
    test_geometry()
    test_tracking()
    test_road_model()
    test_motion()
    test_depth_channels()
    test_filtered_range()
    print("range and tracking: PASS")
