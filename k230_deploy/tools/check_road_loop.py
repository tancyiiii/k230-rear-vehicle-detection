"""Run the packaged board loop against nncase output with mock K230 I/O."""

import argparse
import contextlib
import io
import sys
import types
from pathlib import Path
from unittest.mock import MagicMock, patch
from zipfile import ZipFile

import numpy as np


ROOT = Path(__file__).resolve().parents[1]


def check(package, legacy=False):
    modules = {name: types.ModuleType(name) for name in (
        "image", "nncase_runtime", "ulab", "ulab.numpy", "libs", "libs.AI2D", "libs.AIBase",
        "libs.PipeLine", "media", "media.display", "media.sensor", "media.media", "road_range")}
    modules["ulab.numpy"] = modules["ulab"].numpy = np
    nn = modules["nncase_runtime"]
    nn.ai2d_format = nn.interp_method = nn.interp_mode = MagicMock()
    modules["libs.AI2D"].Ai2d = lambda *args: MagicMock()
    modules["libs.PipeLine"].PipeLine = MagicMock
    modules["libs.PipeLine"].ScopedTiming = lambda *args: contextlib.nullcontext()

    class Base:
        def __init__(self, path, **kwargs):
            self.name = Path(path).stem
            expected = 384 if self.name == "road_384" else 320
            assert kwargs["model_input_size"] == (expected, expected)
            assert kwargs["rgb888p_size"] == [expected, expected]
            self.out = np.load(ROOT / "tmp" / (self.name + "_out.npy"))
            if self.name.startswith("road_"):
                assert self.out.shape == (1, 17, sum((expected//s)**2 for s in (8, 16, 32)))
            loaded.append(self.name)

        def preprocess(self, frame):
            assert not self.name.startswith("person")
            calls.append(frame)
            return [frame]

        def inference(self, tensors):
            assert tensors[0] is calls[-1]
            inferences.append(self.name)
            return [self.out]

        def deinit(self):
            released.append(self.name)

    modules["libs.AIBase"].AIBase = Base
    with ZipFile(package) as archive:
        assert archive.testzip() is None
        source = archive.read("rear_vehicle/rear_vehicle_yolo11.py").decode("utf8")
        ranges = archive.read("rear_vehicle/road_range.py").decode("utf8")
        exec(compile(ranges, "road_range.py", "exec"), vars(modules["road_range"]))
        preferred = getattr(modules["road_range"], "PREFERRED_ROAD_SIZE", 320)
        name = f"road_{preferred}"
        assert f"rear_vehicle/{name}.kmodel" in archive.namelist()
        assert (ROOT / "kmodel" / (name+".kmodel")).read_bytes() == archive.read(f"rear_vehicle/{name}.kmodel")
    scope = {"__name__": "host"}
    with patch.dict(sys.modules, modules):
        exec(compile(source, "rear_vehicle_yolo11.py", "exec"), scope)
    levels = len(scope["RANGE_COEFFICIENTS"])
    assert levels >= 4
    modes = [[name]]
    if legacy:
        modes.extend([["vehicle_range_320", "person_only_320"], ["best_320", "person_320"], ["best_320"]])
    for names in modes:
        loaded, calls, inferences, released = [], [], [], []
        control = MagicMock(command_seq=0)
        control.poll.side_effect = [True]*31 + [False]*2 + [True]*30 + [KeyboardInterrupt()]
        clock = MagicMock()
        clock.ticks_ms.side_effect = iter(range(0, 200000, 15))
        clock.ticks_diff.side_effect = lambda a, b: a-b
        pipeline = MagicMock()
        pipeline.get_frame.side_effect = object
        audio = MagicMock()
        paths = (["road_320", "road_384", "vehicle_range_320", "person_only_320"] if names == [name] else names)
        scope.update(time=clock, VirtualPipeLine=lambda *args: pipeline, AlertController=lambda: audio,
                     Sensor=MagicMock(), MediaManager=MagicMock(), _path_exists=lambda p: Path(p).stem in paths)
        with contextlib.redirect_stdout(io.StringIO()) as stream:
            scope["main"](control)
        logs = stream.getvalue()
        assert loaded == names and released == names[::-1] and inferences == names * 61
        assert len(calls) == pipeline.show_image.call_count == control.notify_detection.call_count == 61
        assert audio.pause.call_count == audio.resume.call_count == 1
        assert "STATS FPS" in logs and "px=" in logs and "error:" not in logs
        assert "learned classes: " + str(levels if names == [name] else 0) in logs
        assert all(isinstance(i, int) for call in pipeline.osd_img.draw_rectangle.call_args_list for i in call.args)
        print(names, "PASS (61 frames, STOP/START, UART, overlay, metrics, cleanup)")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=Path, default=ROOT / "rear_vehicle_320_road.zip")
    parser.add_argument("--legacy", action="store_true", help="Also check legacy simulator .npy files")
    args = parser.parse_args()
    check(args.package, args.legacy)
