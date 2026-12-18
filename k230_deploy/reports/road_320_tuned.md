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
candidate person precision/recall was 0.559/0.064, below the old model's
0.572/0.097. Person detection is therefore not a validated upgrade.

## Distance Test

On the 404-frame rear-view holdout, 92 cars were detected by both systems and
used for paired range comparison. Near-face distance MAE fell from 1.087 m to
0.315 m, and P90 absolute error fell from 2.847 m to 0.795 m. Center-distance
MAE fell from 3.373 m to 0.606 m. Car detection recall on this set was 0.142
before and 0.447 with the candidate, with precision 0.676 and 0.603
respectively. Person range stayed geometric because learned person estimates
were slightly worse on this holdout.

These are conditional end-to-end results, not a fixed-box range-formula
ablation. The baseline matched 127 of 892 eligible cars and the candidate
matched 399, with 92 shared targets. MAE over each system's own matched targets
was 0.843 m for the baseline and 1.952 m for the candidate. The nonshared groups
had 35 baseline-only matches at an estimated 0.202 m MAE and 307 candidate-only
matches at an estimated 2.443 m MAE. Those groups have different distance and
visibility distributions, so these values cannot rank the range formulas. The
fixed-box ablation below shows that the range formula itself improves, while
the candidate's full matched set still has higher MAE than the baseline because
it includes many more difficult and farther detections.

For a fixed-box formula check, the KITTI object validation labels were projected
to the 320x320 camera and the old and learned formulas were applied to the same
ideal boxes. On 7,918 cars, near-face MAE changed from 1.664 m to 1.475 m and P90
from 3.765 m to 3.330 m. This estimator-only gain is on KITTI's camera domain
and its known intrinsics, not on the vehicle's uncalibrated rear camera.

A second fixed-detection-box ablation compares the geometric estimate, the
distance-head training coefficients, and the coefficients shipped in the board
package. On the rear-view holdout, all three used the same 399 detected and
matched cars. MAE was 2.278 m for geometry and 1.952 m for both learned variants;
P90 was 5.280 m and 5.075 m, respectively. On KITTI tracking, the same 7,538
candidate-matched cars had MAE 1.739 m for geometry and 1.529 m for both learned
variants, with P90 4.114 m and 3.688 m. Training and package coefficients match
for every deployed vehicle class. The package omits the person correction
because it was worse on both fixed-box transfers: rear-view MAE was 1.126 m
learned versus 1.081 m geometric, and tracking MAE was 0.770 m versus 0.626 m.
Full per-class, distance-bin, and threshold-boundary results are in
`road_320_final_board/road_range_ablation.json`.

These fixed-box tests isolate the range formula from detector changes. They do
not establish the real camera's absolute accuracy. Rear-view and KITTI tracking
are different camera domains, and KITTI labels do not replace calibration on
the installed camera.

The 4,223-frame KITTI tracking report compares near-face range, center range,
speed, and confirmed danger states across held-out sequences. For cars, paired
near-face MAE fell from 0.896 m to 0.677 m on 914 shared detections. Center
distance MAE fell from 2.210 m to 1.164 m. Speed MAE fell from 2.844 m/s to
1.497 m/s on 610 samples. These speed errors use 10 Hz KITTI labels and are
not road-speed calibration. Per-class reports are in
`road_320_final_board/road_tracking.json`. On these tracking frames, the baseline matched 917 of 8,833
eligible cars and the candidate matched 7,533. Their separate matched-target
MAEs were 0.896 m and 1.511 m, with only 914 shared targets. The candidate's
6,619 candidate-only matches had an estimated 1.626 m MAE. This confirms the
same cohort-selection effect seen on the rear-view holdout. The paired figures
describe common targets and should not be presented as the candidate's overall
range MAE.

## Speed And K230 Build

The 256-frame desktop ONNX Runtime CPU benchmark, with four inference threads,
measured median/P90 latency of 23.18/25.74 ms for the two-model baseline and
10.94/13.44 ms for the single model, including input cast, inference, and
decode. This is a host benchmark and does not establish K230 FPS. Median
latency was 52.8% lower and P90 was 47.8% lower in this desktop test. The old
vehicle and person models total 6,113,632 bytes; the new model is 3,074,032
bytes, about 49.7% smaller on disk.

The final ONNX export is `k230_deploy/onnx/road_320.onnx`. The nncase 2.11.0
K230 build is `k230_deploy/kmodel/road_320.kmodel` (3,074,032 bytes), with
simulator output shape `[1,17,2100]`. In the K230 simulator, 48 frames from each
of three buckets were compared with ONNX. Vehicle detections were 183 TP/40 FP
for ONNX and 180 TP/44 FP for the quantized model. Person detections were 88
TP/22 FP and 87 TP/22 FP. In 48 KITTI road frames, paired near-face car MAE was
1.249 m for ONNX and 1.207 m for the quantized model over 71 common detections.
This checks conversion behavior only. Target-board speed, quantized accuracy in
the camera pipeline, and real-camera range accuracy remain unverified.

The latest end-to-end and geometry outputs, evaluated with the board's shipped
range coefficients, are in `road_320_final_board/`. They supersede earlier
host-side reports that loaded a different experiment coefficient file.

## Training Sources And Terms

- Existing project labels are from the supplied archive. Their separate redistribution license is not recorded here.
- KITTI data terms are documented at <https://www.cvlibs.net/datasets/kitti/>. The download script identifies CC BY-NC-SA 3.0.
- Argoverse 2 Sensor is documented at <https://www.argoverse.org/av2.html> under CC BY-NC-SA 4.0.
- COCO annotations are documented at <https://cocodataset.org/>. Individual images retain their source-specific terms.
- YOLO11n initialization and training used Ultralytics. Check its current licensing terms at <https://github.com/ultralytics/ultralytics> before distributing weights or using them commercially.

Review the original data and model terms for the intended deployment. The
dataset sources and model weights are not bundled with the candidate package.
