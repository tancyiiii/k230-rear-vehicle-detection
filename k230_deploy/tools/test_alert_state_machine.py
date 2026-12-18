"""Host-side tests for the K230 alert state machine without audio hardware."""

import ast
from pathlib import Path


SOURCE = Path(__file__).parents[1] / "board" / "rear_vehicle_yolo11.py"


class FakeTime:
    def __init__(self):
        self.now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, left, right):
        return left - right

    def sleep_ms(self, duration):
        self.now += duration


class FakeStream:
    def __init__(self, owner, fake_time, on_write=None):
        self.owner = owner
        self.fake_time = fake_time
        self.on_write = on_write
        self.writes = 0

    def write(self, _chunk):
        self.writes += 1
        self.fake_time.now += 250
        if self.on_write is not None:
            self.on_write(self)


def load_controller(fake_time):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    selected = []
    names = {
        "SPEECH_PLAY_WINDOW_MS",
        "ALERT_REPEAT_COOLDOWN_MS",
        "ALERT_STATE_IDLE",
        "ALERT_STATE_TRIGGERED",
        "ALERT_STATE_PLAYING",
        "ALERT_STATE_LOOP_WAIT",
        "ALERT_STATE_STOPPING",
        "ALERT_STATE_NAMES",
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            target_names = {t.id for t in node.targets if isinstance(t, ast.Name)}
            if target_names & names:
                selected.append(node)
        elif isinstance(node, ast.ClassDef) and node.name == "AlertController":
            selected.append(node)
    module = ast.Module(body=selected, type_ignores=[])
    ast.fix_missing_locations(module)
    namespace = {
        "time": fake_time,
        "_thread": object(),
        "ENABLE_PERSON_SPEAKER": True,
        "ENABLE_VEHICLE_SPEAKER": True,
        "YbBuzzer": None,
        "YbSpeaker": None,
        "pyaudio": None,
        "SPEAKER_FRAME_SAMPLES": 1,
        "USE_SPEECH_PROMPT": False,
        "SPEECH_PERSON_PCM_PATH": "",
        "SPEECH_VEHICLE_PCM_PATH": "",
        "SPEECH_GAIN": 1.0,
        "BUZZER_FREQUENCY": 1,
        "BUZZER_DURATION_S": 0.01,
        "BUZZER_PRESET": {"waveform": "square"},
        "BUZZER_VOLUME": 1,
        "BUZZER_BEEPS": 1,
        "BUZZER_GAP_MS": 0,
        "_make_tone_bytes": lambda *_args, **_kwargs: b"1234",
        "_boost_pcm": lambda data, _gain: data,
    }
    exec(compile(module, str(SOURCE), "exec"), namespace)
    return namespace["AlertController"], namespace


def make_controller(controller_type, prompt_chunks=8):
    controller = controller_type.__new__(controller_type)
    controller.level = 1
    controller._closed = False
    controller._stream = None
    controller._audio = None
    controller._speaker = None
    controller._thread = 123
    controller._buzzer = None
    controller._buzzer_active = False
    controller._buzzer_kind = 0
    controller._thread_done = False
    controller._speech_person = b"x" * (prompt_chunks * 4)
    controller._speech_vehicle = b"v" * (prompt_chunks * 4)
    controller._fallback_tone = b"f" * 4
    controller._frame_bytes = 4
    controller._silence = b"\x00" * 4
    controller._prompt_kind = 0
    controller._last_prompt_ms = None
    controller._last_prompt_key = 0
    controller.state = 0
    controller.person_detected = True
    controller.play_window_start = 0
    controller.playing = False
    controller.loop_enabled = False
    controller.paused = False
    controller._audio_cancel_seq = 0
    controller.stop_requested = False
    controller._requested_level = 1
    controller._requested_prompt_kind = 1
    controller._active_level = 0
    controller._active_prompt_kind = 0
    return controller


def test_disappearance_finishes_current_prompt():
    fake_time = FakeTime()
    controller_type, _ = load_controller(fake_time)
    controller = make_controller(controller_type)

    def disappear(stream):
        if stream.writes == 4:
            controller.person_detected = False
            controller._requested_level = 0
            controller._requested_prompt_kind = 0

    stream = FakeStream(controller, fake_time, disappear)
    controller._stream = stream
    original_set_state = controller._set_state

    def set_state_and_finish(state):
        original_set_state(state)
        if state == 0 and stream.writes:
            controller._closed = True

    controller._set_state = set_state_and_finish
    controller._run()
    assert stream.writes == 8, stream.writes


def test_present_waits_four_seconds_after_each_prompt():
    fake_time = FakeTime()
    controller_type, _ = load_controller(fake_time)
    controller = make_controller(controller_type, prompt_chunks=4)

    stream = FakeStream(controller, fake_time)
    controller._stream = stream
    original_set_state = controller._set_state

    starts = []
    ends = []

    def set_state_and_finish(state):
        original_set_state(state)
        if state == 2:
            starts.append(fake_time.now)
        if state == 3:
            ends.append(fake_time.now)
            if len(ends) == 3:
                controller._closed = True

    controller._set_state = set_state_and_finish
    controller._run()
    assert starts == [0, 5000, 10000], starts
    assert ends == [1000, 6000, 11000], ends
    assert all(start - end == 4000 for start, end in zip(starts[1:], ends))
    assert stream.writes == 12


def test_cooldown_survives_flicker_and_kind_or_risk_changes():
    fake_time = FakeTime()
    controller_type, _ = load_controller(fake_time)
    controller = make_controller(controller_type)
    assert controller._trigger_ready()  # No delay on the first detection.
    controller._last_prompt_ms = 0  # A prompt can complete at tick zero.
    fake_time.now = 3999
    for level, person, kind in ((0, False, 0), (1, True, 1), (2, True, 1), (1, False, 2)):
        controller.update(level, person, kind)
        assert not controller._trigger_ready()
    fake_time.now = 4000
    assert controller._trigger_ready()
    controller.update(0, False, 0)
    assert not controller._trigger_ready()


def test_stop_aborts_on_frame_boundary():
    fake_time = FakeTime()
    controller_type, _ = load_controller(fake_time)
    controller = make_controller(controller_type)

    def stop_after_first_frame(stream):
        if stream.writes == 1:
            controller.stop_requested = True

    stream = FakeStream(controller, fake_time, stop_after_first_frame)
    controller._stream = stream
    controller._run()
    assert stream.writes == 1, stream.writes
    assert controller.state == 4, controller.state


def test_pause_keeps_worker_reusable():
    fake_time = FakeTime()
    controller_type, _ = load_controller(fake_time)
    controller = make_controller(controller_type)

    def pause_after_first_frame(stream):
        if stream.writes == 1:
            controller.pause()

    stream = FakeStream(controller, fake_time, pause_after_first_frame)
    controller._stream = stream
    original_set_state = controller._set_state

    def set_state_and_finish(state):
        original_set_state(state)
        if controller.paused and state == 0:
            controller.resume()
            controller._closed = True

    controller._set_state = set_state_and_finish
    controller._run()
    assert stream.writes == 1, stream.writes
    assert not controller.stop_requested
    assert not controller.paused


def test_updates_do_not_spawn_threads():
    fake_time = FakeTime()
    controller_type, _ = load_controller(fake_time)
    controller = make_controller(controller_type)
    class FakeBuzzer:
        off_calls = 0

        def off(self):
            self.off_calls += 1

    controller._buzzer = buzzer = FakeBuzzer()
    controller._buzzer_kind = 0
    controller._stream = object()
    controller._thread = 123
    for _ in range(100):
        controller.update(1, True, 1)
    assert controller._thread == 123
    assert buzzer.off_calls == 0  # Inference must not truncate the active chirp.
    controller.update(0, False, 0)
    assert buzzer.off_calls == 1


if __name__ == "__main__":
    test_disappearance_finishes_current_prompt()
    test_present_waits_four_seconds_after_each_prompt()
    test_cooldown_survives_flicker_and_kind_or_risk_changes()
    test_stop_aborts_on_frame_boundary()
    test_pause_keeps_worker_reusable()
    test_updates_do_not_spawn_threads()
    print("alert state machine tests: PASS")
