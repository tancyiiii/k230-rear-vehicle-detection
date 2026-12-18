# -*- coding: utf-8 -*-
"""K230 rear-vehicle recognition with YOLO11 and speaker alerts.

Deploy layout on the K230 SD card:
    /sdcard/rear_vehicle/road_320.kmodel or road_384.kmodel
    /sdcard/rear_vehicle/road_range.py
    /sdcard/rear_vehicle/rear_vehicle_yolo11.py
Older vehicle_range_320 + person_only_320 models remain supported.

This script follows the official CanMV K230 PipeLine/AIBase/Ai2d workflow.
"""

import gc
import math
import os
import sys
import time

import image
import nncase_runtime as nn
import ulab.numpy as np
from libs.AI2D import Ai2d
from libs.AIBase import AIBase
from libs.PipeLine import PipeLine, ScopedTiming
from media.display import *
from media.media import *
from media.sensor import *

try:
    import _thread
except BaseException:
    _thread = None

from array import array

try:
    from ybUtils.YbSpeaker import YbSpeaker
except BaseException:
    YbSpeaker = None

try:
    from ybUtils.YbBuzzer import YbBuzzer
except BaseException:
    YbBuzzer = None

try:
    import media.pyaudio as pyaudio
except BaseException:
    try:
        import pyaudio
    except BaseException:
        pyaudio = None

try:
    from serial_control import SerialControl
except BaseException:
    SerialControl = None

try:
    from road_range import RANGE_COEFFICIENTS
except ImportError:
    RANGE_COEFFICIENTS = {}

try:
    from road_range import PREFERRED_ROAD_SIZE
except ImportError:
    PREFERRED_ROAD_SIZE = 320


# ---------------------------- deployment settings ----------------------------
APP_DIR = "/sdcard/rear_vehicle"
KMODEL_PATH = APP_DIR + "/best_320.kmodel"
RANGE_MODEL_PATH = APP_DIR + "/vehicle_range_320.kmodel"
COMPACT_PERSON_PATH = APP_DIR + "/person_only_320.kmodel"
ROAD_MODEL_PATH = APP_DIR + "/road_320.kmodel"
ROAD_384_PATH = APP_DIR + "/road_384.kmodel"
MODEL_INPUT_SIZE = 320
PERSON_KMODEL_PATH = "/sdcard/rear_vehicle/person_320.kmodel"
PERSON_CLASS_ID = 6
RGB888P_SIZE = [320, 320]
DISPLAY_SIZE = [800, 480]
DISPLAY_MODE = "virt"  # "virt" for CanMV IDE, "lcd" physical screen, "hdmi"

LABELS = ["bus", "car", "microbus", "motorbike", "pickup-van", "truck", "person"]
VEHICLE_WIDTHS_M = [2.5, 1.8, 2.0, 0.8, 2.0, 2.5, 0.8]
PERSON_HEIGHT_M = 1.7
TARGET_HEIGHTS_M = [3.1, 1.5, 2.1, 1.5, 1.9, 3.0, PERSON_HEIGHT_M]
VEHICLE_CLASS_MAP = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5}
PERSON_CLASS_MAP = {0: PERSON_CLASS_ID}
ROAD_CLASS_MAP = {0: 0, 1: 1, 2: 2, 3: 3, 4: 4, 5: 5, 6: PERSON_CLASS_ID}
# Optional auxiliary sigmoid channels. They are not detection scores.
DEPTH_CHANNELS = {0: 11, 1: 12, 3: 13, 4: 14, 5: 15, 6: 16}
DEPTH_CORRECTION_SCALE = 0.40

CONFIDENCE_THRESHOLD = 0.40
NMS_THRESHOLD = 0.40
MAX_BOXES = 50
CLASS_MIN_CONFIDENCE = {0: 0.65, 1: 0.45, 2: 0.50, 3: 0.45, 4: 0.60, 5: 0.65, 6: 0.20}
ROAD_MIN_CONFIDENCE = {0: 0.325, 1: 0.300, 2: 0.275, 3: 0.300, 4: 0.300, 5: 0.250, 6: 0.325}
ROAD_384_CONFIDENCE = {0: 0.65, 1: 0.45, 2: 0.50, 3: 0.45, 4: 0.60, 5: 0.65, 6: 0.20}
MAX_BUS_AREA_RATIO = 0.55
WHOLE_FRAME_AREA_RATIO = 0.88

HORIZONTAL_FOV_DEG = 120.0
# GC2093 full-frame mode in the boot logs. Set both focal lengths in
# AI-frame pixels when calibrated, including any crop or nonuniform resize.
SOURCE_ASPECT_RATIO = 1920.0 / 1080.0
FOCAL_X_PX = None
FOCAL_Y_PX = None
SAFE_DISTANCE_M = 25.0
DANGER_DISTANCE_M = 10.0
ATTENTION_SPEED_MPS = 0.2
PERSON_SAFE_DISTANCE_M = 40.0
PERSON_DANGER_DISTANCE_M = 15.0
RANGE_WINDOW_MS = 420
RANGE_RESET_MS = 350
RISK_CONFIRM_FRAMES = 2
STARTUP_GRACE_MS = 1200

ENABLE_PERSON_SPEAKER = True
ENABLE_VEHICLE_SPEAKER = True
SPEAKER_SAMPLE_RATE = 44100
SPEAKER_FRAME_SAMPLES = 1024
# PCM prompts have a low speech average level; apply a strong boost for audibility.
# _boost_pcm() hard-limits samples to avoid 16-bit overflow.
SPEAKER_AMPLITUDE = 1.0
# Raise the speech average level while keeping hard limiting for 16-bit output.
SPEECH_GAIN = 12.0
SPEECH_PERSON_PCM_PATH = "/sdcard/rear_vehicle/attention_person.pcm"
SPEECH_VEHICLE_PCM_PATH = "/sdcard/rear_vehicle/attention_vehicle.pcm"
USE_SPEECH_PROMPT = True
ALERT_REPEAT_COOLDOWN_MS = 4000  # Silent delay after each completed prompt.
SPEECH_REPEAT_ATTENTION_MS = ALERT_REPEAT_COOLDOWN_MS
SPEECH_REPEAT_DANGER_MS = ALERT_REPEAT_COOLDOWN_MS
SPEECH_PLAY_WINDOW_MS = 5000

ALERT_STATE_IDLE = 0
ALERT_STATE_TRIGGERED = 1
ALERT_STATE_PLAYING = 2
ALERT_STATE_LOOP_WAIT = 3
ALERT_STATE_STOPPING = 4
ALERT_STATE_NAMES = ("IDLE", "TRIGGERED", "PLAYING", "LOOP_WAIT", "STOPPING")
# Keep the hardware buzzer on the tested 2700 Hz tone.
BUZZER_TONE = "classic"
BUZZER_TONE_PRESETS = {
    "piercing": {
        "frequencies": (4000, 5200),
        "duration_s": 0.055,
        "gap_ms": 25,
        "beeps": 2,
        "waveform": "square",
    },
    "classic": {
        "frequencies": (2800,),
        "duration_s": 0.08,
        "gap_ms": 70,
        "beeps": 2,
        "waveform": "sine",
    },
    "alarm": {
        "frequencies": (3200, 4800),
        "duration_s": 0.07,
        "gap_ms": 30,
        "beeps": 2,
        "waveform": "square",
    },
    "soft": {
        "frequencies": (2200,),
        "duration_s": 0.12,
        "gap_ms": 100,
        "beeps": 2,
        "waveform": "sine",
    },
}
BUZZER_PRESET = BUZZER_TONE_PRESETS.get(
    BUZZER_TONE, BUZZER_TONE_PRESETS["piercing"]
)
# Match ``voice -1.py``: a warm 2700 Hz two-beep alert at full volume.
BUZZER_FREQUENCY = 2700
BUZZER_VOLUME = 100
BUZZER_DURATION_S = 0.08
BUZZER_GAP_MS = 70
BUZZER_BEEPS = 2

TRACK_IOU_THRESHOLD = 0.30
TRACK_MAX_AGE_MS = 1200
DEBUG_LOG_EVERY_FRAMES = 30

COLOR_SAFE = (255, 40, 210, 80)
COLOR_ATTENTION = (255, 255, 210, 30)
COLOR_DANGER = (255, 255, 40, 40)
COLOR_TEXT = (255, 255, 255, 255)


def _clamp(value, low, high):
    if value < low:
        return low
    if value > high:
        return high
    return value


def _box_iou(a, b):
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    intersection = iw * ih
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - intersection
    if union <= 0.0:
        return 0.0
    return intersection / union


class VirtualPipeLine:
    """Official K230 layer pipeline using the CanMV IDE virtual frame buffer.

    chn0 输出 YUV 并 bind_layer 到显示视频层（摄像头原图直通），
    chn2 输出 RGB888P 供 AI 推理，OSD 用独立 ARGB8888 图层叠加检测框。
    """

    def __init__(self, rgb888p_size, display_size):
        self.rgb888p_size = [ALIGN_UP(rgb888p_size[0], 16), rgb888p_size[1]]
        self.display_size = [ALIGN_UP(display_size[0], 16), display_size[1]]
        self.sensor = None
        self.osd_img = None
        self.ready = False

    def create(self):
        self.sensor = Sensor(id=2)
        self.sensor.reset()
        self.sensor.set_framesize(width=self.display_size[0], height=self.display_size[1], chn=CAM_CHN_ID_0)
        self.sensor.set_pixformat(PIXEL_FORMAT_YUV_SEMIPLANAR_420, chn=CAM_CHN_ID_0)
        self.sensor.set_framesize(width=self.rgb888p_size[0], height=self.rgb888p_size[1], chn=CAM_CHN_ID_2)
        self.sensor.set_pixformat(PIXEL_FORMAT_RGB_888_PLANAR, chn=CAM_CHN_ID_2)
        self.osd_img = image.Image(self.display_size[0], self.display_size[1], image.ARGB8888)
        bind_info = self.sensor.bind_info(x=0, y=0, chn=CAM_CHN_ID_0)
        Display.bind_layer(**bind_info, layer=Display.LAYER_VIDEO1)
        Display.init(Display.VIRT, width=self.display_size[0], height=self.display_size[1], to_ide=True)
        MediaManager.init()
        self.sensor.run()
        self.ready = True

    def get_frame(self):
        ai_frame = self.sensor.snapshot(chn=CAM_CHN_ID_2)
        return ai_frame.to_numpy_ref()

    def show_image(self):
        Display.show_image(self.osd_img, 0, 0, Display.LAYER_OSD3)

    def destroy(self):
        if self.sensor is not None:
            try:
                self.sensor.stop()
            except BaseException:
                pass
        try:
            Sensor.deinit()
        except BaseException:
            pass
        try:
            Display.deinit()
        except BaseException:
            pass
        try:
            # force=True is required when the application will be started
            # again in the same MicroPython VM.  The default force=False only
            # clears Python bookkeeping and leaves the K230 VB subsystem
            # allocated, causing the next MediaManager.init() to fail.
            MediaManager.deinit(force=True)
        except BaseException:
            pass
        self.sensor = None
        self.osd_img = None
        self.ready = False
        gc.collect()
        time.sleep_ms(200)


class DetectionApp(AIBase):
    def __init__(
        self,
        kmodel_path,
        model_input_size,
        rgb888p_size,
        display_size,
        class_map,
        confidence_threshold=CONFIDENCE_THRESHOLD,
        target_class_index=None,
        debug_mode=0,
    ):
        super().__init__(
            kmodel_path,
            model_input_size=model_input_size,
            rgb888p_size=rgb888p_size,
            debug_mode=debug_mode,
        )
        self.model_input_size = model_input_size
        self.rgb888p_size = rgb888p_size
        self.display_size = display_size
        self.debug_mode = debug_mode
        self.class_map = class_map
        self.confidence_threshold = confidence_threshold
        self.target_class_index = target_class_index
        self.x_factor = float(rgb888p_size[0]) / float(model_input_size[0])
        self.y_factor = float(rgb888p_size[1]) / float(model_input_size[1])
        self.colors = [
            (255, 220, 20, 60),
            (255, 119, 11, 32),
            (255, 0, 0, 142),
            (255, 0, 0, 230),
            (255, 106, 0, 228),
            (255, 0, 60, 100),
            (255, 255, 255, 255),
        ]
        self.ai2d = Ai2d(debug_mode)
        self.ai2d.set_ai2d_dtype(
            nn.ai2d_format.NCHW_FMT,
            nn.ai2d_format.NCHW_FMT,
            np.uint8,
            np.uint8,
        )

    def config_preprocess(self):
        self.ai2d.resize(nn.interp_method.tf_bilinear, nn.interp_mode.half_pixel)
        self.ai2d.build(
            [1, 3, self.rgb888p_size[1], self.rgb888p_size[0]],
            [1, 3, self.model_input_size[1], self.model_input_size[0]],
        )

    def postprocess(self, results):
        if not results:
            return []

        output = results[0]
        if len(output.shape) == 3:
            output = output[0]
        if len(output.shape) != 2:
            return []

        # YOLO output may be (4 + classes, anchors) or (anchors, 4 + classes).
        if output.shape[0] < output.shape[1]:
            output = output.transpose()

        combined = self.class_map is ROAD_CLASS_MAP
        if combined and output.shape[1] not in (11, 17):
            raise ValueError("Unexpected road model output channels")
        boxes_data = output[:, 0:4]
        if self.target_class_index is None:
            scores_data = output[:, 4:11] if combined else output[:, 4:]
            best_scores = np.max(scores_data, axis=1)
        else:
            best_scores = output[:, 4 + self.target_class_index]
        selected = np.nonzero(best_scores >= self.confidence_threshold)[0]
        if not len(selected):
            return []
        if self.target_class_index is None:
            best_classes = np.argmax(scores_data, axis=1)

        boxes = []
        scores = []
        class_ids = []
        corrections = []
        has_depth = combined and output.shape[1] == 17
        thresholds = CLASS_MIN_CONFIDENCE
        if combined:
            thresholds = ROAD_384_CONFIDENCE if self.rgb888p_size[0] == 384 else ROAD_MIN_CONFIDENCE
        for selected_index in selected:
            index = int(selected_index)
            best_score = float(best_scores[index])
            if self.target_class_index is None:
                model_class = int(best_classes[index])
            else:
                model_class = self.target_class_index
            best_class = self.class_map.get(model_class)
            if best_class is None:
                continue
            if best_score < thresholds.get(best_class, CONFIDENCE_THRESHOLD):
                continue

            cx = float(boxes_data[index, 0])
            cy = float(boxes_data[index, 1])
            width = float(boxes_data[index, 2])
            height = float(boxes_data[index, 3])
            # Keep subpixel extents for small, distant targets.
            left = (cx - 0.5 * width) * self.x_factor
            top = (cy - 0.5 * height) * self.y_factor
            right = (cx + 0.5 * width) * self.x_factor
            bottom = (cy + 0.5 * height) * self.y_factor

            left = _clamp(left, 0, self.rgb888p_size[0] - 1)
            top = _clamp(top, 0, self.rgb888p_size[1] - 1)
            right = _clamp(right, left + 1, self.rgb888p_size[0])
            bottom = _clamp(bottom, top + 1, self.rgb888p_size[1])
            box_width = right - left
            box_height = bottom - top
            if box_width < 4 or box_height < 4:
                continue

            area_ratio = float(box_width * box_height) / float(
                self.rgb888p_size[0] * self.rgb888p_size[1]
            )
            if area_ratio > WHOLE_FRAME_AREA_RATIO:
                continue
            if best_class == 0 and area_ratio > MAX_BUS_AREA_RATIO and best_score < 0.90:
                continue
            if best_class in (4, 5) and area_ratio > 0.72 and best_score < 0.90:
                continue

            boxes.append([left, top, right, bottom])
            scores.append(best_score)
            class_ids.append(best_class)
            if has_depth:
                channel = DEPTH_CHANNELS.get(best_class)
                value = float(output[index, channel]) if channel is not None else 0.5
                corrections.append(1.0 + DEPTH_CORRECTION_SCALE * (value - 0.5))

        keep = self._nms(boxes, scores, class_ids)
        result = []
        for index in keep:
            row = boxes[index] + [scores[index], class_ids[index]]
            if has_depth:
                row.append(corrections[index])
            result.append(row)
        return result

    def _nms(self, boxes, scores, class_ids):
        if not boxes:
            return []
        order = list(range(len(scores)))
        order.sort(key=lambda item: scores[item], reverse=True)
        keep = []
        for current in order:
            suppressed = False
            for previous in keep:
                # A rider can overlap a motorbike. Keep person and vehicle
                # suppression groups independent even on the combined model.
                if (class_ids[previous] == PERSON_CLASS_ID) != (class_ids[current] == PERSON_CLASS_ID):
                    continue
                if _box_iou(boxes[previous], boxes[current]) >= NMS_THRESHOLD:
                    suppressed = True
                    break
            if suppressed:
                continue
            keep.append(current)
            if len(keep) == MAX_BOXES:
                break
        return keep

    def draw_result(self, pipeline, detections, overall_risk):
        # OSD 是独立 ARGB 图层；clear 只清检测框，摄像头画面由视频层直通，不受影响。
        pipeline.osd_img.clear()
        for detection in detections:
            x1, y1, x2, y2 = detection[:4]
            class_id = int(detection[5])
            score = float(detection[4])
            distance = float(detection[6])
            risk = int(detection[7])
            color = self.colors[class_id % len(self.colors)]
            if risk == 2:
                color = COLOR_DANGER
            elif risk == 1:
                color = COLOR_ATTENTION

            x = int(x1 * self.display_size[0] / self.rgb888p_size[0])
            y = int(y1 * self.display_size[1] / self.rgb888p_size[1])
            width = int((x2 - x1) * self.display_size[0] / self.rgb888p_size[0])
            height = int((y2 - y1) * self.display_size[1] / self.rgb888p_size[1])
            pipeline.osd_img.draw_rectangle(
                x,
                y,
                width,
                height,
                color=color,
                thickness=4,
            )
            text = "{} {:.2f} {:.1f}m".format(
                LABELS[class_id],
                score,
                distance,
            )
            pipeline.osd_img.draw_string_advanced(
                _clamp(x, 0, self.display_size[0] - 180),
                _clamp(y - 40, 0, self.display_size[1] - 32),
                28,
                text,
                color=COLOR_TEXT,
            )

        status = "SAFE"
        status_color = COLOR_SAFE
        if overall_risk == 1:
            status = "ATTENTION"
            status_color = COLOR_ATTENTION
        elif overall_risk == 2:
            status = "DANGER"
            status_color = COLOR_DANGER
        pipeline.osd_img.draw_string_advanced(
            12,
            12,
            36,
            "REAR: " + status,
            color=status_color,
        )


class SimpleTracker:
    def __init__(self, motion=False):
        self.tracks = []
        self.next_id = 1
        self.motion = motion

    def _associate_motion(self, detections, now_ms):
        # Match by extrapolated centre and the last observed box. Use the
        # unmodified detection for ranging, without feeding prediction back.
        pairs = []
        for j, track in enumerate(self.tracks):
            dt = time.ticks_diff(now_ms, track["last_seen_ms"])
            a, b, c, d = track["bbox"]
            vx, vy = track.get("flow", (0.0, 0.0))
            dx, dy = vx * min(dt, 180), vy * min(dt, 180)
            predicted = (a+dx, b+dy, c+dx, d+dy)
            for i, box in enumerate(detections):
                if box[5] != track["class_id"]:
                    continue
                score = _box_iou(predicted, box[:4])
                if dx or dy:
                    score = max(score, 0.89 * _box_iou(track["bbox"], box[:4]))
                if score >= (0.25 if dt <= 150 else TRACK_IOU_THRESHOLD):
                    pairs.append((score if dt <= 150 else 0.7*score, i, j))
        pairs.sort(reverse=True)
        used = [False] * len(detections)
        for _, i, j in pairs:
            track = self.tracks[j]
            if used[i] or track["matched"]:
                continue
            used[i] = True
            box = detections[i]
            dt = time.ticks_diff(now_ms, track["last_seen_ms"])
            if dt > 0:
                a, b, c, d = track["bbox"]
                dx = 0.5 * (box[0]+box[2]-a-c) / dt
                dy = 0.5 * (box[1]+box[3]-b-d) / dt
                vx, vy = track.get("flow", (dx, dy))
                track["flow"] = (0.5*(vx+dx), 0.5*(vy+dy))
            track["bbox"] = box[:4]
            track["score"] = float(box[4])
            track["depth_factor"] = box[6] if len(box) > 6 else 1.0
            track["last_seen_ms"] = now_ms
            track["matched"] = True
        return [box for i, box in enumerate(detections) if not used[i]]

    def update(self, detections, now_ms):
        # Expire before association. A late match must not resurrect old speed.
        max_age_ms = RANGE_RESET_MS if self.motion else TRACK_MAX_AGE_MS
        self.tracks = [
            track for track in self.tracks
            if time.ticks_diff(now_ms, track["last_seen_ms"]) <= max_age_ms
        ]
        for track in self.tracks:
            track["matched"] = False

        unmatched = self._associate_motion(detections, now_ms) if self.motion else []
        for detection in (() if self.motion else detections):
            best_track = None
            best_iou = 0.0
            for track in self.tracks:
                if track["matched"] or track["class_id"] != int(detection[5]):
                    continue
                iou = _box_iou(track["bbox"], detection[:4])
                if iou > best_iou:
                    best_iou = iou
                    best_track = track
            if best_track is not None and best_iou >= TRACK_IOU_THRESHOLD:
                best_track["bbox"] = detection[:4]
                best_track["score"] = float(detection[4])
                best_track["depth_factor"] = detection[6] if len(detection) > 6 else 1.0
                best_track["last_seen_ms"] = now_ms
                best_track["matched"] = True
            else:
                unmatched.append(detection)

        for detection in unmatched:
            track = {
                "id": self.next_id,
                "bbox": detection[:4],
                "score": float(detection[4]),
                "depth_factor": detection[6] if len(detection) > 6 else 1.0,
                "class_id": int(detection[5]),
                "last_seen_ms": now_ms,
                "matched": True,
                "history": [],
                "distance_m": 0.0,
                "speed_mps": 0.0,
                "candidate_risk": 0,
                "risk_frames": 0,
                "risk": 0,
            }
            self.next_id += 1
            self.tracks.append(track)

        return self.tracks


class RiskController:
    def __init__(self, frame_width_px, frame_height_px=320, fx=None, fy=None, coefficients=None):
        self.width = frame_width_px
        self.height = frame_height_px
        self.coefficients = coefficients or {}
        half_fov = math.radians(HORIZONTAL_FOV_DEG * 0.5)
        self.fx = fx or FOCAL_X_PX or frame_width_px / (2.0 * math.tan(half_fov))
        self.fy = fy or FOCAL_Y_PX or self.fx * SOURCE_ASPECT_RATIO * frame_height_px / frame_width_px

    def measure(self, class_id, bbox):
        x1, y1, x2, y2 = bbox
        width_scale = self.fx / max(1.0, x2 - x1)
        height_scale = self.fy / max(1.0, y2 - y1)
        clipped_x = x1 <= 1 or x2 >= self.width - 1
        clipped_y = y1 <= 1 or y2 >= self.height - 1
        learned = self.coefficients.get(class_id)
        if learned is not None and not clipped_x and not clipped_y:
            return learned[0] + learned[1] * height_scale + learned[2] * width_scale
        by_width = width_scale * VEHICLE_WIDTHS_M[class_id]
        by_height = height_scale * TARGET_HEIGHTS_M[class_id]
        if clipped_x and clipped_y:
            return min(by_width, by_height)
        if clipped_y:
            return by_width
        if clipped_x or class_id == PERSON_CLASS_ID:
            return by_height
        # A car seen at an angle exposes its side, inflating apparent width.
        # Heavy vehicles and motorcycles have less predictable heights.
        weight = 0.7 if class_id == 1 else 0.35
        if by_width < 0.75 * by_height:
            weight = 0.9 if class_id == 1 else 0.6
        return by_width + weight * (by_height - by_width)

    def near_offset(self, class_id, bbox):
        learned = self.coefficients.get(class_id)
        if learned is None:
            return 0.0
        x1, y1, x2, y2 = bbox
        if x1 <= 1 or x2 >= self.width - 1 or y1 <= 1 or y2 >= self.height - 1:
            return 0.0
        return learned[3]

    def gap(self, class_id, bbox, factor=1.0):
        offset = self.near_offset(class_id, bbox)
        gap = self.measure(class_id, bbox) - offset
        if offset and 0.8 <= factor <= 1.2:
            gap *= factor
        return max(0.1, gap)

    def smooth(self, track, now_ms, measured):
        if self.coefficients:
            return self.filter_range(track, now_ms, measured)
        # Estimate the present value and slope, not the delayed window mean.
        history = track["history"]
        if history and time.ticks_diff(now_ms, history[-1][0]) > RANGE_RESET_MS:
            history.clear()
            track["outlier"] = 0
            track["risk_frames"] = 0
        while history and (len(history) >= 7 or
                           time.ticks_diff(now_ms, history[0][0]) > RANGE_WINDOW_MS):
            history.pop(0)
        if len(history) >= 2:
            dt = time.ticks_diff(now_ms, history[-1][0]) * 0.001
            prediction = track["distance_m"] - track["speed_mps"] * dt
            # Bound the influence of an isolated bad box. A sustained change
            # is admitted on its second observation.
            limit = max(0.5, track["distance_m"] * 0.09, 20 * dt)
            residual = measured - prediction
            if abs(residual) > limit and residual * track.get("outlier", 0) <= 0:
                track["outlier"] = residual
                measured = prediction + _clamp(residual, -limit, limit)
            else:
                track["outlier"] = 0
        history.append((now_ms, measured))
        if len(history) == 1:
            return measured, 0.0
        # Least squares with age relative to now. Positive slope means closing.
        sum_t = sum_d = sum_tt = sum_td = 0.0
        for stamp, distance in history:
            age = time.ticks_diff(now_ms, stamp) * 0.001
            sum_t += age
            sum_d += distance
            sum_tt += age * age
            sum_td += age * distance
        count = len(history)
        denominator = count * sum_tt - sum_t * sum_t
        if denominator <= 0.000001:
            return measured, 0.0
        speed = _clamp((count * sum_td - sum_t * sum_d) / denominator, -40.0, 40.0)
        estimate = (sum_d - speed * sum_t) / count
        return _clamp(estimate, measured * 0.7, measured * 1.3), speed

    def filter_range(self, track, now_ms, measured):
        """Two-state Kalman filter with elapsed time in seconds and depth in m."""
        history = track["history"]
        person = track["class_id"] == PERSON_CLASS_ID
        if history and time.ticks_diff(now_ms, history[-1][0]) > RANGE_RESET_MS:
            history.clear()
            track["outlier"] = 0.0
            track["risk_frames"] = 0
        # A fixed percentage error in apparent size translates to a growing
        # range variance. Pedestrian boxes fluctuate with pose and stride.
        sigma = max(0.10, measured * (0.075 if person else 0.06))
        variance = sigma * sigma
        if not history:
            track["covariance"] = (variance, 0.0, 25.0 if person else 144.0)
            history.append((now_ms, measured))
            return measured, 0.0
        dt = max(0.0, time.ticks_diff(now_ms, history[-1][0]) * 0.001)
        if len(history) >= 2:
            history.pop(0)
        history.append((now_ms, measured))
        # Filter state uses signed range rate. Public speed is positive
        # when closing, hence the sign reversal on input and output.
        rate = -track["speed_mps"]
        prediction = track["distance_m"] + rate * dt
        a, b, c = track["covariance"]
        q = 6.25 if person else 25.0
        a += dt * (2.0 * b + c * dt) + q * dt * dt * dt / 3.0
        b += dt * (c + 0.5 * q * dt)
        c += q * dt
        total = a + variance
        k0, k1 = a / total, b / total
        residual = measured - prediction
        limit = 3.0 * math.sqrt(total)
        if abs(residual) > limit and residual * track.get("outlier", 0.0) <= 0:
            # Limit one bad measurement. Accept persistent changes promptly.
            track["outlier"] = residual
            residual = _clamp(residual, -limit, limit)
        else:
            track["outlier"] = 0.0
        track["covariance"] = (a * (1.0 - k0), b * (1.0 - k0), max(0.0, c - b * k1))
        estimate = _clamp(prediction + k0 * residual, measured * 0.7, measured * 1.3)
        return estimate, _clamp(-rate - k1 * residual, -40.0, 40.0)

    def evaluate(self, tracks, now_ms):
        overall = 0
        results = []
        for track in tracks:
            if not track["matched"]:
                track["risk_frames"] = 0
                continue
            class_id = track["class_id"]
            # Train on KITTI centre Z, then range to the nearby face for the
            # rider display and both alert thresholds. Smooth only that gap.
            offset = self.near_offset(class_id, track["bbox"])
            measured = self.gap(class_id, track["bbox"], track.get("depth_factor", 1.0))
            distance, speed = self.smooth(track, now_ms, measured)
            track["distance_m"] = distance
            track["center_m"] = distance + offset
            track["speed_mps"] = speed

            is_person = class_id == PERSON_CLASS_ID
            danger = PERSON_DANGER_DISTANCE_M if is_person else DANGER_DISTANCE_M
            attention = PERSON_SAFE_DISTANCE_M if is_person else SAFE_DISTANCE_M
            if offset:
                learned = self.coefficients[class_id]
                danger *= 1.0 + learned[4]
                attention *= 1.0 + learned[5]
            if distance <= danger:
                risk = 2
            elif distance <= attention and (
                is_person or len(track["history"]) == 1 or speed >= ATTENTION_SPEED_MPS
            ):
                risk = 1
            else:
                risk = 0

            if risk == 0:
                track["candidate_risk"] = 0
                track["risk_frames"] = 0
                confirmed_risk = 0
            else:
                if risk == track.get("candidate_risk", 0):
                    track["risk_frames"] = track.get("risk_frames", 0) + 1
                else:
                    track["candidate_risk"] = risk
                    track["risk_frames"] = 1
                confirmed_risk = risk if track["risk_frames"] >= RISK_CONFIRM_FRAMES else 0

            track["risk"] = confirmed_risk
            if confirmed_risk > overall:
                overall = confirmed_risk
            results.append(track)
        return results, overall


def _make_tone_bytes(
    frequency,
    duration_ms,
    amplitude=SPEAKER_AMPLITUDE,
    waveform="square",
):
    """Generate a selectable sine, square, or sawtooth buzzer tone."""
    sample_count = int(SPEAKER_SAMPLE_RATE * duration_ms / 1000)
    amplitude_value = int(32767 * amplitude)
    samples = array("h")
    for index in range(sample_count):
        phase = (frequency * index / SPEAKER_SAMPLE_RATE) % 1.0
        if waveform == "sine":
            value = int(amplitude_value * math.sin(2.0 * math.pi * phase))
        elif waveform == "saw":
            value = int(amplitude_value * (2.0 * phase - 1.0))
        else:
            fundamental = 1.0 if phase < 0.5 else -1.0
            third = 1.0 if (phase * 3.0) % 1.0 < 0.5 else -1.0
            fifth = 1.0 if (phase * 5.0) % 1.0 < 0.5 else -1.0
            value = int(
                amplitude_value
                * (0.55 * fundamental + 0.30 * third + 0.15 * fifth)
            )
        samples.append(value)
        samples.append(value)
    return bytes(samples)


def _boost_pcm(data, gain):
    """Increase 16-bit little-endian stereo PCM level with hard limiting."""
    if gain <= 1.0:
        return data
    samples = array("h")
    for offset in range(0, len(data) - 1, 2):
        sample = data[offset] | (data[offset + 1] << 8)
        if sample >= 32768:
            sample -= 65536
        sample = int(sample * gain)
        if sample > 32767:
            sample = 32767
        elif sample < -32768:
            sample = -32768
        samples.append(sample)
    return bytes(samples)


class AlertController:
    """Non-blocking K230 speaker alert using the onboard codec and YbSpeaker."""

    def __init__(self):
        self.level = 0
        self._closed = False
        self._stream = None
        self._audio = None
        self._speaker = None
        self._thread = None
        self._thread_done = False
        self._fallback_last_ms = 0
        self._frame_bytes = SPEAKER_FRAME_SAMPLES * 4
        self._silence = bytes(self._frame_bytes)
        self._speech_person = None
        self._speech_vehicle = None
        self._prompt_kind = 0
        self._fallback_tone = None
        self._buzzer = None
        self._buzzer_active = False
        self._buzzer_kind = 0
        self._last_buzzer_ms = 0
        self._last_buzzer_kind = 0
        self._last_prompt_ms = None
        self._last_prompt_key = 0
        # The inference loop publishes detection state.  Only the worker
        # thread owns PCM playback, so a disappearing target cannot truncate
        # the prompt that is already playing.
        self.state = ALERT_STATE_IDLE
        self.person_detected = False
        self.play_window_start = 0
        self.playing = False
        self.loop_enabled = False
        # paused is a reversible UART STOP state. stop_requested/_closed are
        # terminal and are used only by close() during final application exit.
        self.paused = False
        self._audio_cancel_seq = 0
        self.stop_requested = False
        self._requested_level = 0
        self._requested_prompt_kind = 0
        self._active_level = 0
        self._active_prompt_kind = 0

        # Keep the hardware chirp independent from the PCM speaker path.
        if YbBuzzer is not None:
            try:
                self._buzzer = YbBuzzer()
            except BaseException as error:
                print("buzzer init failed:", error)

        if not (ENABLE_PERSON_SPEAKER or ENABLE_VEHICLE_SPEAKER):
            return
        if pyaudio is None or YbSpeaker is None:
            print("speaker unavailable: pyaudio=", pyaudio, "YbSpeaker=", YbSpeaker)
            return

        try:
            self._speaker = YbSpeaker()
            self._speaker.enable()
            self._audio = pyaudio.PyAudio()
            # The official K230 example configures audio VB buffers before
            # MediaManager.init(), then opens the output stream after it.
            self._audio.initialize(SPEAKER_FRAME_SAMPLES)
            self._fallback_tone = _make_tone_bytes(
                BUZZER_FREQUENCY,
                int(BUZZER_DURATION_S * 1000),
                waveform=BUZZER_PRESET["waveform"],
            )
            if USE_SPEECH_PROMPT:
                for path, attribute in (
                    (SPEECH_PERSON_PCM_PATH, "_speech_person"),
                    (SPEECH_VEHICLE_PCM_PATH, "_speech_vehicle"),
                ):
                    try:
                        with open(path, "rb") as speech_file:
                            speech = speech_file.read()
                        if not speech or len(speech) % 4 != 0:
                            raise ValueError("invalid stereo PCM data")
                        setattr(self, attribute, _boost_pcm(speech, SPEECH_GAIN))
                        print("speech prompt loaded:", path, len(speech))
                    except BaseException as error:
                        setattr(self, attribute, None)
                        print("speech prompt load failed:", path, error)
        except BaseException as error:
            print("speaker prepare failed:", error)
            self._safe_close(close_buzzer=False)

    def start(self):
        if self._audio is None or self._stream is not None:
            return
        if _thread is None:
            print("speaker disabled: _thread unavailable")
            self._safe_close(close_buzzer=False)
            return
        try:
            self._stream = self._audio.open(
                format=self._audio.get_format_from_width(2),
                channels=2,
                rate=44100,
                input=0,
                output=1,
                frames_per_buffer=SPEAKER_FRAME_SAMPLES,
            )
            self._thread = _thread.start_new_thread(self._run, ())
            print("speaker ready: rate=44100")
        except BaseException as error:
            print("speaker start failed:", error)
            self._safe_close(close_buzzer=False)

    def _start_buzzer_alert(self, kind):
        if self._buzzer is None or _thread is None:
            return False
        self._buzzer_kind = int(kind)
        if self._buzzer_active:
            return False
        now_ms = time.ticks_ms()
        buzzer_key = self.level * 10 + self._buzzer_kind
        if (
            self._last_buzzer_ms != 0
            and time.ticks_diff(now_ms, self._last_buzzer_ms) < ALERT_REPEAT_COOLDOWN_MS
        ):
            return False
        self._buzzer_active = True
        try:
            _thread.start_new_thread(self._buzzer_alert_worker, ())
            self._last_buzzer_kind = buzzer_key
            self._last_buzzer_ms = now_ms
            return True
        except BaseException as error:
            # A full thread pool or a board-specific thread error must not
            # terminate the camera/inference loop.
            self._buzzer_active = False
            print("buzzer thread start failed:", error)
            return False

    def _buzzer_alert_worker(self):
        try:
            active_kind = self._buzzer_kind
            for beep_index in range(BUZZER_BEEPS):
                if (
                    self._closed
                    or self.paused
                    or self.level <= 0
                    or self._buzzer_kind != active_kind
                ):
                    return
                self._buzzer.on(BUZZER_FREQUENCY, BUZZER_VOLUME, BUZZER_DURATION_S)
                # YbBuzzer.on() is non-blocking; keep each beep alive like
                # voice -1.py before applying the inter-beep gap.
                time.sleep_ms(int(BUZZER_DURATION_S * 1000))
                if beep_index + 1 < BUZZER_BEEPS:
                    time.sleep_ms(BUZZER_GAP_MS)
        except BaseException as error:
            print("buzzer alert failed:", error)
        finally:
            try:
                self._buzzer.off()
            except BaseException:
                pass
            self._buzzer_active = False

    def update(self, level, person_present=False, prompt_kind=0):
        if self._closed or self.paused:
            return
        level = int(level)
        prompt_kind = int(prompt_kind)
        self.level = level
        self.person_detected = bool(person_present)
        self._requested_level = level
        self._requested_prompt_kind = prompt_kind
        self._buzzer_kind = prompt_kind if level > 0 else 0
        if level > 0 and prompt_kind > 0:
            if self._stream is None:
                self._start_buzzer_alert(prompt_kind)
        else:
            if self._buzzer is not None:
                try:
                    self._buzzer.off()
                except BaseException:
                    pass
        if self._stream is None:
            return

    def _set_state(self, state):
        if self.state == state:
            return
        old_state = ALERT_STATE_NAMES[self.state]
        self.state = state
        print("[{}] speaker state:".format(time.ticks_ms()), old_state, "->", ALERT_STATE_NAMES[state])

    def _source_is_present(self, prompt_kind):
        if prompt_kind == 1:
            return (
                self.person_detected
                and self._requested_level > 0
                and self._requested_prompt_kind == 1
            )
        return (
            self._requested_level > 0
            and self._requested_prompt_kind == prompt_kind
        )

    def _trigger_ready(self):
        if self._requested_level <= 0 or self._requested_prompt_kind <= 0:
            return False
        if self._requested_prompt_kind == 1:
            if not self.person_detected:
                return False
        return (
            self._last_prompt_ms is None
            or time.ticks_diff(time.ticks_ms(), self._last_prompt_ms)
            >= ALERT_REPEAT_COOLDOWN_MS
        )

    def _write_buffer(self, data):
        if self._stream is None or not data:
            return False
        cancel_seq = self._audio_cancel_seq
        position = 0
        while position < len(data):
            # A disappearing detection does not abort a prompt.  UART STOP or
            # controller shutdown may abort at a PCM frame boundary.
            if self._closed or self.stop_requested:
                return False
            if self.paused or cancel_seq != self._audio_cancel_seq:
                return None
            chunk = data[position:position + self._frame_bytes]
            if len(chunk) < self._frame_bytes:
                chunk = chunk + self._silence[len(chunk):]
            try:
                self._stream.write(chunk)
            except BaseException as error:
                # Audio devices can disappear independently of the camera.
                # Disable only the audio path and keep detection running.
                print("speaker write failed:", error)
                self._safe_close(close_buzzer=False)
                return False
            position += self._frame_bytes
        return True

    def _run(self):
        try:
            while not self._closed:
                if self.stop_requested:
                    self._set_state(ALERT_STATE_STOPPING)
                    break
                if self.paused:
                    self.playing = False
                    self.loop_enabled = False
                    self._active_level = 0
                    self._active_prompt_kind = 0
                    if self.state != ALERT_STATE_IDLE:
                        self._set_state(ALERT_STATE_STOPPING)
                        self._set_state(ALERT_STATE_IDLE)
                    time.sleep_ms(10)
                    continue

                if self.state == ALERT_STATE_IDLE:
                    self.playing = False
                    self.loop_enabled = False
                    if self._trigger_ready():
                        self._set_state(ALERT_STATE_TRIGGERED)
                    else:
                        time.sleep_ms(10)
                    continue

                if self.state == ALERT_STATE_TRIGGERED:
                    self._active_level = self._requested_level
                    self._active_prompt_kind = self._requested_prompt_kind
                    if (
                        self._active_level <= 0
                        or self._active_prompt_kind <= 0
                        or not self._source_is_present(self._active_prompt_kind)
                    ):
                        self._set_state(ALERT_STATE_IDLE)
                        continue
                    self.play_window_start = time.ticks_ms()
                    self.loop_enabled = True
                    self._prompt_kind = self._active_prompt_kind
                    self._set_state(ALERT_STATE_PLAYING)
                    continue

                if self.state == ALERT_STATE_PLAYING:
                    prompt_kind = self._active_prompt_kind
                    speech = (
                        self._speech_person
                        if prompt_kind == 1
                        else self._speech_vehicle
                        if prompt_kind == 2
                        else None
                    )
                    data = speech if speech is not None else self._fallback_tone
                    self._start_buzzer_alert(prompt_kind)
                    self.playing = True
                    completed = self._write_buffer(data)
                    self.playing = False
                    if completed is None:
                        if not self.stop_requested and not self._closed:
                            self.loop_enabled = False
                            self._active_level = 0
                            self._active_prompt_kind = 0
                            self._set_state(ALERT_STATE_STOPPING)
                            self._set_state(ALERT_STATE_IDLE)
                            continue
                    if not completed:
                        self._set_state(ALERT_STATE_STOPPING)
                        break
                    self._last_prompt_key = self._active_level * 10 + prompt_kind
                    self._last_prompt_ms = time.ticks_ms()
                    self._set_state(ALERT_STATE_LOOP_WAIT)
                    continue

                if self.state == ALERT_STATE_LOOP_WAIT:
                    # Every prompt finishes before a full silent delay begins.
                    # Flicker, risk changes and person/vehicle switches cannot
                    # bypass this shared delay. STOP remains checked above.
                    if time.ticks_diff(time.ticks_ms(), self._last_prompt_ms) < ALERT_REPEAT_COOLDOWN_MS:
                        time.sleep_ms(10)
                        continue
                    self.loop_enabled = False
                    self._active_level = 0
                    self._active_prompt_kind = 0
                    self._set_state(ALERT_STATE_IDLE)
                    continue

                if self.state == ALERT_STATE_STOPPING:
                    if self.paused and not self.stop_requested and not self._closed:
                        self._set_state(ALERT_STATE_IDLE)
                        continue
                    break

                self._set_state(ALERT_STATE_IDLE)
                time.sleep_ms(10)
        except BaseException as error:
            print("speaker thread stopped:", error)
        finally:
            self.playing = False
            self.loop_enabled = False
            self._thread_done = True

    def pause(self):
        """Abort audio at the next PCM frame but keep the worker alive."""
        if self._closed:
            return
        self._audio_cancel_seq += 1
        self.paused = True
        self.level = 0
        self.person_detected = False
        self.play_window_start = 0
        self.loop_enabled = False
        self._requested_level = 0
        self._requested_prompt_kind = 0
        self._active_level = 0
        self._active_prompt_kind = 0
        self._buzzer_kind = 0
        if self._buzzer is not None:
            try:
                self._buzzer.off()
            except BaseException:
                pass
        print("speaker paused")

    def resume(self):
        """Return a paused worker to IDLE without recreating audio."""
        if self._closed:
            return
        was_paused = self.paused
        self.paused = False
        self.level = 0
        self.person_detected = False
        self.play_window_start = 0
        self.playing = False
        self.loop_enabled = False
        self._requested_level = 0
        self._requested_prompt_kind = 0
        self._active_level = 0
        self._active_prompt_kind = 0
        self._last_prompt_ms = None
        self._last_prompt_key = 0
        self._set_state(ALERT_STATE_IDLE)
        if was_paused:
            print("speaker resumed")

    def request_stop(self):
        """Terminal stop used only by close(), never by UART 00."""
        self.stop_requested = True
        self.level = 0
        self.person_detected = False
        self._requested_level = 0
        self._requested_prompt_kind = 0
        self._buzzer_kind = 0
        if self._buzzer is not None:
            try:
                self._buzzer.off()
            except BaseException:
                pass

    def _safe_close(self, close_buzzer=True):
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            except BaseException:
                pass
            try:
                self._stream.close()
            except BaseException:
                pass
            self._stream = None
        if self._audio is not None:
            try:
                self._audio.terminate()
            except BaseException:
                pass
            self._audio = None
        if self._speaker is not None:
            try:
                self._speaker.disable()
            except BaseException:
                pass
            self._speaker = None
        if close_buzzer and self._buzzer is not None:
            try:
                self._buzzer.off()
            except BaseException:
                pass
            self._buzzer = None

    def close(self):
        self.request_stop()
        self._closed = True
        if self._thread is not None:
            for _ in range(20):
                if self._thread_done:
                    break
                time.sleep_ms(50)
            self._thread = None
        self._safe_close()


def exitpoint():
    try:
        os.exitpoint()
    except AttributeError:
        pass


def _path_exists(path):
    try:
        os.stat(path)
        return True
    except BaseException:
        return False


def main(control=None, control_factory=None):
    has_320 = _path_exists(ROAD_MODEL_PATH)
    has_384 = _path_exists(ROAD_384_PATH)
    use_384 = has_384 and (PREFERRED_ROAD_SIZE == 384 or not has_320)
    combined = has_320 or has_384
    size = 384 if use_384 else MODEL_INPUT_SIZE
    ai_size = [size, size] if combined else RGB888P_SIZE
    thresholds = ROAD_384_CONFIDENCE if use_384 else ROAD_MIN_CONFIDENCE
    if DISPLAY_MODE == "virt":
        pipeline = VirtualPipeLine(ai_size, DISPLAY_SIZE)
    else:
        pipeline = PipeLine(
            rgb888p_size=ai_size,
            display_size=DISPLAY_SIZE,
            display_mode=DISPLAY_MODE,
            debug_mode=0,
        )
    vehicle_detector = None
    person_detector = None
    alert = AlertController()
    owns_control = False
    try:
        print("MAIN_START: initializing camera, display, KPU and speaker")
        pipeline.create()
        vehicle_path = RANGE_MODEL_PATH if _path_exists(RANGE_MODEL_PATH) else KMODEL_PATH
        if combined:
            vehicle_path = ROAD_384_PATH if use_384 else ROAD_MODEL_PATH
        person_path = COMPACT_PERSON_PATH if _path_exists(COMPACT_PERSON_PATH) else PERSON_KMODEL_PATH
        vehicle_detector = DetectionApp(
            vehicle_path,
            model_input_size=(size, size),
            rgb888p_size=ai_size,
            display_size=DISPLAY_SIZE,
            class_map=ROAD_CLASS_MAP if combined else VEHICLE_CLASS_MAP,
            confidence_threshold=min(thresholds.values()) if combined else CONFIDENCE_THRESHOLD,
            debug_mode=0,
        )
        vehicle_detector.config_preprocess()
        if combined:
            person_path = "integrated"
        elif _path_exists(person_path):
            try:
                person_detector = DetectionApp(
                    person_path,
                    model_input_size=(MODEL_INPUT_SIZE, MODEL_INPUT_SIZE),
                    rgb888p_size=RGB888P_SIZE,
                    display_size=DISPLAY_SIZE,
                    class_map=PERSON_CLASS_MAP,
                    confidence_threshold=0.20,
                    target_class_index=0,
                    debug_mode=0,
                )
            except BaseException as error:
                print("person model disabled:", error)
                if person_detector is not None:
                    try:
                        person_detector.deinit()
                    except BaseException:
                        pass
                person_detector = None
        else:
            print("person model missing, vehicle-only mode:", PERSON_KMODEL_PATH)
        print("rear vehicle ready:", vehicle_path, "person:", person_path if combined or person_detector else None, "person_speaker:", ENABLE_PERSON_SPEAKER, "vehicle_speaker:", ENABLE_VEHICLE_SPEAKER, "display:", DISPLAY_MODE)
        tracker = SimpleTracker(motion=combined)
        learned = RANGE_COEFFICIENTS if combined else {}
        risk_controller = RiskController(ai_size[0], ai_size[1], coefficients=learned)
        print("range fx/fy (px):", risk_controller.fx, risk_controller.fy,
              "learned classes:", len(learned))
        if combined and not learned:
            print("road_range.py missing, using geometric ranging")
        alert.start()
        # Start UART only after camera/display/models are fully initialized.
        # Starting a blocking UART reader before pipeline.create() can prevent
        # the camera preview from becoming ready on some K230 firmwares.
        if control is None:
            if control_factory is not None:
                control = control_factory()
            elif SerialControl is not None:
                control = SerialControl()
                owns_control = True
        if control is not None:
            control.start_reader()
        startup_ms = time.ticks_ms()
        was_enabled = True
        last_command_seq = control.command_seq if control is not None else 0
        frame_count = 0
        fps_start_ms = startup_ms
        capture_ms = 0
        detect_ms = 0
        risk_ms = 0
        draw_ms = 0
        show_ms = 0

        while True:
            exitpoint()
            enabled = control.poll() if control is not None else True
            if control is not None and control.command_seq != last_command_seq:
                last_command_seq = control.command_seq
                print(
                    "CONTROL COMMAND #{}: {}".format(
                        last_command_seq, "START" if enabled else "STOP"
                    )
                )
            if not enabled:
                if was_enabled:
                    alert.pause()
                    print("MAIN PAUSED: UART STOP; camera/KPU/UART remain alive")
                    was_enabled = False
                time.sleep_ms(20)
                continue
            if not was_enabled:
                # Drop stale tracking/audio state. Hardware and threads are
                # deliberately retained, so START is immediate and repeatable.
                tracker = SimpleTracker(motion=combined)
                frame_count = 0
                startup_ms = time.ticks_ms()
                fps_start_ms = startup_ms
                capture_ms = 0
                detect_ms = 0
                risk_ms = 0
                draw_ms = 0
                show_ms = 0
                alert.resume()
                was_enabled = True
                print("MAIN RESUMED: UART START; same main loop and resources")
            with ScopedTiming("total", 0):
                loop_start = time.ticks_ms()
                frame = pipeline.get_frame()
                capture_end = time.ticks_ms()
                vehicle_tensors = vehicle_detector.preprocess(frame)
                vehicle_results = vehicle_detector.inference(vehicle_tensors)
                detections = vehicle_detector.postprocess(vehicle_results)
                if person_detector is not None:
                    # Both models consume the same RGB uint8 NCHW 320x320 frame.
                    person_results = person_detector.inference(vehicle_tensors)
                    detections.extend(person_detector.postprocess(person_results))
                infer_end = time.ticks_ms()
                now_ms = infer_end
                if control is not None:
                    # Use fresh model results, independently of risk/audio and
                    # stale tracks. UART control shares one 8-second cooldown.
                    control.notify_detection(bool(detections), now_ms)
                tracks = tracker.update(detections, capture_end)
                current, overall_risk = risk_controller.evaluate(tracks, capture_end)
                person_alert = 0
                vehicle_alert = 0
                for track in current:
                    if track["risk"] <= 0:
                        continue
                    if track["class_id"] == PERSON_CLASS_ID:
                        if track["risk"] > person_alert:
                            person_alert = track["risk"]
                    else:
                        if track["risk"] > vehicle_alert:
                            vehicle_alert = track["risk"]

                alert_risk = 0
                if ENABLE_PERSON_SPEAKER and person_alert > alert_risk:
                    alert_risk = person_alert
                if ENABLE_VEHICLE_SPEAKER and vehicle_alert > alert_risk:
                    alert_risk = vehicle_alert

                if time.ticks_diff(now_ms, startup_ms) < STARTUP_GRACE_MS:
                    overall_risk = 0
                    alert_risk = 0
                track_end = time.ticks_ms()
                draw_detections = []
                for track in current:
                    draw_detections.append(
                        track["bbox"]
                        + [track["score"], track["class_id"], track["distance_m"], track["risk"]]
                    )
                vehicle_detector.draw_result(pipeline, draw_detections, overall_risk)
                draw_end = time.ticks_ms()
                pipeline.show_image()
                show_end = time.ticks_ms()
                prompt_kind = 0
                if person_alert > 0 and alert_risk > 0:
                    prompt_kind = 1
                elif vehicle_alert > 0 and alert_risk > 0:
                    prompt_kind = 2
                alert.update(alert_risk, person_alert > 0 and alert_risk > 0, prompt_kind)

                capture_ms += time.ticks_diff(capture_end, loop_start)
                detect_ms += time.ticks_diff(infer_end, capture_end)
                risk_ms += time.ticks_diff(track_end, infer_end)
                draw_ms += time.ticks_diff(draw_end, track_end)
                show_ms += time.ticks_diff(show_end, draw_end)

                frame_count += 1
                if DEBUG_LOG_EVERY_FRAMES > 0 and frame_count % DEBUG_LOG_EVERY_FRAMES == 0:
                    detail_parts = []
                    for track in current:
                        detail_parts.append("{}:{:.2f}/{:.1f}m/W{}%/H{}%/R{}/px={:.2f}x{:.2f}".format(
                            LABELS[track["class_id"]],
                            track["score"],
                            track["distance_m"],
                            int((track["bbox"][2] - track["bbox"][0]) * 100 / ai_size[0]),
                            int((track["bbox"][3] - track["bbox"][1]) * 100 / ai_size[1]),
                            track["risk"],
                            track["bbox"][2] - track["bbox"][0],
                            track["bbox"][3] - track["bbox"][1],
                        ))
                    detail_text = ";".join(detail_parts)
                    people = sum(1 for det in detections if det[5] == PERSON_CLASS_ID)
                    elapsed_ms = time.ticks_diff(now_ms, fps_start_ms)
                    if elapsed_ms > 0:
                        print("STATS FPS={:.2f} DET={} VEH={} PERSON={} RISK={} SPK={} DETAILS={} ms(cap={:.1f},detect={:.1f},risk={:.1f},draw={:.1f},show={:.1f})".format(
                            DEBUG_LOG_EVERY_FRAMES * 1000.0 / elapsed_ms,
                            len(draw_detections),
                            len(detections) - people,
                            people,
                            overall_risk,
                            alert_risk,
                            detail_text,
                            capture_ms / float(DEBUG_LOG_EVERY_FRAMES),
                            detect_ms / float(DEBUG_LOG_EVERY_FRAMES),
                            risk_ms / float(DEBUG_LOG_EVERY_FRAMES),
                            draw_ms / float(DEBUG_LOG_EVERY_FRAMES),
                            show_ms / float(DEBUG_LOG_EVERY_FRAMES),
                        ))
                    fps_start_ms = now_ms
                    capture_ms = 0
                    detect_ms = 0
                    risk_ms = 0
                    draw_ms = 0
                    show_ms = 0
                if frame_count % 10 == 0:
                    gc.collect()
    except KeyboardInterrupt:
        pass
    except BaseException as error:
        print("rear vehicle error:", error)
        raise
    finally:
        if alert is not None:
            try:
                alert.close()
            except BaseException as error:
                print("alert cleanup error:", error)
        if owns_control and control is not None:
            try:
                control.close()
            except BaseException as error:
                print("control cleanup error:", error)
        if person_detector is not None:
            try:
                person_detector.deinit()
            except BaseException as error:
                print("person detector cleanup error:", error)
        if vehicle_detector is not None:
            try:
                vehicle_detector.deinit()
            except BaseException as error:
                print("vehicle detector cleanup error:", error)
        try:
            pipeline.destroy()
        except BaseException as error:
            print("pipeline cleanup error:", error)
        try:
            Sensor.deinit()
        except BaseException as error:
            print("forced sensor cleanup error:", error)
        # Also cover the imported PipeLine implementation used by LCD/HDMI.
        # Calling force deinit again is harmless and closes any VB state left
        # behind by a partial create/destroy failure.
        try:
            MediaManager.deinit(force=True)
        except BaseException as error:
            print("forced media cleanup error:", error)
        gc.collect()
        time.sleep_ms(300)
        print("MAIN_STOPPED: all application resources released")


if __name__ == "__main__":
    main()






