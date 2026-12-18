"""Keep COCO class 0 at all three YOLO11 outputs before K230 quantization."""
from pathlib import Path

import numpy as np
import onnx
from onnx import numpy_helper


def main():
    folder = Path(__file__).resolve().parents[1] / "onnx"
    model = onnx.load(folder / "person_320.onnx")
    initializers = {tensor.name: tensor for tensor in model.graph.initializer}
    for level in range(3):
        for key in ("weight", "bias"):
            name = f"model.23.cv3.{level}.2.{key}"
            tensor = initializers[name]
            if tensor.dims[0] != 80:
                raise ValueError("Expected YOLO11 COCO head")
            tensor.CopyFrom(numpy_helper.from_array(numpy_helper.to_array(tensor)[:1], name))
    for name, before, after in (
        ("/model.23/Constant_output_0", [1, 144, -1], [1, 65, -1]),
        ("onnx::Split_562", [64, 80], [64, 1]),
    ):
        tensor = initializers[name]
        np.testing.assert_array_equal(numpy_helper.to_array(tensor), before)
        tensor.CopyFrom(numpy_helper.from_array(np.array(after, dtype=np.int64), name))
    del model.graph.value_info[:]
    model.graph.output[0].type.tensor_type.shape.dim[1].dim_value = 5
    for prop in model.metadata_props:
        if prop.key == "names":
            prop.value = "{0: 'person'}"
    model = onnx.shape_inference.infer_shapes(model, strict_mode=True)
    onnx.checker.check_model(model, full_check=True)
    onnx.save(model, folder / "person_only_320.onnx")


if __name__ == "__main__":
    main()
