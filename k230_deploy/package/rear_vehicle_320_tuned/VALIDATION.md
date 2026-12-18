# Trained 320 Road Model Candidate

## Result

This is a measured software candidate, not a field-validated distance sensor.
No intrinsics or focal-length calibration for the actual rear camera were
available. The board source therefore retains its 120-degree horizontal-FOV
assumption. The model has not been run on the target board or vehicle.

The candidate is a single fine-tuned YOLO11n detector with seven classes and a
per-class auxiliary distance-correction head. The host decoder ignores the
auxiliary channels when selecting detections. The K230 package keeps person
distance on the existing geometry estimate because the rear-view holdout did
not show a consistent benefit from a learned person correction.

## Data

Detection fine-tuning used 7,548 project images with 53,667 labels, 3,712 KITTI
images with 16,711 boxes, and 8,221 COCO images with 38,148 boxes. The separate
COCO slice contains 9,387 images, including 1,171 background images, and
38,428 boxes. Source-level counts, hashes, and split checks are in
`k230_deploy/reports/road_sources.json`.

The distance head was fitted with KITTI object labels and Argoverse 2 sensor
annotations. KITTI object train/validation images are disjoint. KITTI tracking
sequences 0001, 0004, 0007, 0008, 0015, 0019, and 0020 were held out as complete
sequences, totaling 4,223 frames. A separate 404-frame rear-view holdout was
used for transfer evaluation.

## Detection Test

On the 965-frame project test split, with the final thresholds
`[0.325, 0.300, 0.275, 0.300, 0.300, 0.250, 0.325]`, the single model reached
precision 0.823, recall 0.752, and F1 0.786. The previous two-model setup reached
0.904, 0.647, and 0.754. The candidate found 3,971 of 5,284 vehicle labels,
compared with 3,417 before, and produced 852 false detections versus 363. The
reported vehicle F1 gain comes with a substantial false-positive increase.
The person threshold is 0.325, selected on the validation sweep for higher
precision. On KITTI tracking, person detection precision/recall at this
threshold was 0.720/0.409 and produced 456 unmatched danger detections, versus
0.126/0.035 and 114 for the old model. On the separate rear-camera holdout,
however, candidate person recall remained below the old model (0.064 versus
0.097). Person detection is therefore not a validated upgrade.

## Distance Test

On the 404-frame rear-view holdout, 92 cars were detected by both systems and
used for paired range comparison. Near-face distance MAE fell from 1.087 m to
0.315 m, and P90 absolute error fell from 2.847 m to 0.795 m. Center-distance
MAE fell from 3.373 m to 0.606 m. Car detection recall on this set was 0.142
before and 0.447 with the candidate, with precision 0.676 and 0.603
respectively. Person range stayed geometric because learned person estimates
were slightly worse on this holdout.

The shared-target numbers are conditional. The baseline matched 127 of 892
eligible cars and the candidate matched 399, with 92 shared targets. Across
each system's own matched cars, near-face MAE was 0.843 m for the baseline and
1.952 m for the candidate. The extra matches have a different visibility and
distance distribution, so the paired MAE does not describe all candidate
detections.

A fixed-detection-box ablation isolates the range formula. On the rear-view
holdout, the same 399 candidate-matched cars had MAE 2.278 m with geometry and
1.952 m with either the training coefficients or the package coefficients. P90
was 5.280 m and 5.075 m, respectively. On 4,223 held-out KITTI tracking frames,
the same 7,538 candidate-matched cars had MAE 1.739 m with geometry and 1.529 m
with the learned coefficients; P90 was 4.114 m and 3.688 m. The vehicle
coefficients in this package match those used by the fitted distance head. The
person correction is excluded from the package because it increased fixed-box
MAE on rear-view and KITTI tracking data. Per-class and distance-bin results
are in `k230_deploy/reports/road_320_final_board/` in the workspace.

The 4,223-frame KITTI tracking report compares near-face range, center range,
speed, and confirmed danger states across held-out sequences. For cars, paired
near-face MAE fell from 0.896 m to 0.677 m on 914 shared detections. Center
distance MAE fell from 2.210 m to 1.164 m. Speed MAE fell from 2.844 m/s to
1.497 m/s on 610 samples. These speed errors use 10 Hz KITTI labels and are
not road-speed calibration. The baseline matched 917 of 8,833 eligible cars
and the candidate matched 7,533. Across their own matched targets, near-face
MAE was 0.896 m and 1.511 m, with 914 shared targets. These paired results do
not describe the candidate's full matched set. Per-class reports are in
`k230_deploy/reports/road_320_final_board/` in the workspace.

## Speed And K230 Build

The 256-frame desktop ONNX Runtime CPU benchmark, with four inference threads,
measured median/P90 latency of 23.18/25.74 ms for the two-model baseline and
10.94/13.44 ms for the single model, including input cast, inference, and
decode. This is a host benchmark and does not establish K230 FPS.

The final ONNX export is `k230_deploy/onnx/road_320.onnx`. The nncase 2.11.0
K230 build is `k230_deploy/kmodel/road_320.kmodel` (3,074,032 bytes), with
simulator output shape `[1,17,2100]`. In the K230 simulator, 48 frames from each
of three buckets were compared with ONNX. Vehicle detections were 183 TP/40 FP
for ONNX and 180 TP/44 FP for the quantized model. Person detections were 88
TP/22 FP and 87 TP/22 FP. In 48 KITTI road frames, paired near-face car MAE was
1.249 m for ONNX and 1.207 m for the quantized model over 71 common detections.
This checks conversion behavior only. Target-board speed, quantized accuracy in
the camera pipeline, and real-camera range accuracy remain unverified.

## Training Sources And Terms

- Existing project labels are from the supplied archive. Their separate redistribution license is not recorded here.
- KITTI data terms are documented at <https://www.cvlibs.net/datasets/kitti/>. The download script identifies CC BY-NC-SA 3.0.
- Argoverse 2 Sensor is documented at <https://www.argoverse.org/av2.html> under CC BY-NC-SA 4.0.
- COCO annotations are documented at <https://cocodataset.org/>. Individual images retain their source-specific terms.
- YOLO11n initialization and training used Ultralytics. Check its current licensing terms at <https://github.com/ultralytics/ultralytics> before distributing weights or using them commercially.

Review the original data and model terms for the intended deployment. The
dataset sources and model weights are not bundled with the candidate package.
