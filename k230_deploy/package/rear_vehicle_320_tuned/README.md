# K230 320 road model candidate v1.1

This is an experimental candidate package for the K230 rear-camera application.
It uses one 320x320 model for vehicles and people, with a learned distance
correction for supported vehicle classes. Keep the current SD-card deployment
as the rollback copy until the candidate has been checked on the target board
and camera.

## Contents

- `main.py` is the UART-aware startup supervisor.
- `rear_vehicle/rear_vehicle_yolo11.py` is the application and 17-channel output decoder.
- `rear_vehicle/road_320.kmodel` is the quantized K230 model.
- `rear_vehicle/road_range.py` contains the fitted range coefficients.
- `rear_vehicle/serial_control.py`, `labels.txt`, and the two PCM prompts are runtime files.
- `MODEL_MANIFEST.json` records the model hash, shapes, and score thresholds.

To test, copy `main.py` to the SD-card root and copy the contents of
`rear_vehicle/` to `/sdcard/rear_vehicle/`. First preserve the current files so
the previous deployment can be restored. The application log should identify
`road_320.kmodel`, report the learned vehicle classes, and show a 320x320 input.

## Validation status

The model was compiled with nncase 2.11.0 and compared with its ONNX model in
the K230 simulator. Dataset metrics and desktop ONNX timing are recorded in
the companion `VALIDATION.md`. Simulator timing is not a K230 board
frame-rate measurement. This workspace has no calibration data for the actual
camera and no target-board run of this candidate, so its displayed distances
are estimates and its on-road accuracy and FPS are unverified.

The selected thresholds trade precision for recall. On the project test split,
the candidate makes more false detections than the previous two-model setup.
The thresholds are 0.325, 0.300, 0.275, 0.300, 0.300, 0.250, and 0.325 in
class order bus, car, microbus, motorbike, pickup-van, truck, person. Person
detection did not improve consistently on the separate rear-camera holdout.
Validate false alerts and distance behavior on a closed course before any
regular use.

## Data and licensing

Training used the existing project labels, KITTI, COCO, and Argoverse 2. Their
terms differ. KITTI and Argoverse 2 include non-commercial/share-alike terms,
the COCO images have source-specific terms, and the base YOLO11 weights and
Ultralytics code have their own license. Review the source terms before
redistributing the trained weights or using this package commercially. The
training images are not included here.
