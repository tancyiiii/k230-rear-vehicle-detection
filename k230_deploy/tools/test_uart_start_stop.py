"""Persistent-loop STOP/START test without K230 hardware."""

import importlib.util
from pathlib import Path


SERIAL_SOURCE = Path(__file__).parents[1] / "board" / "serial_control.py"


class FakeControl:
    def __init__(self):
        self.enabled = True

    def receive(self, value):
        if value in (b"\x00", b"00", b"00\r\n"):
            self.enabled = False
        elif value in (b"\x01", b"01", b"01\r\n"):
            self.enabled = True

    def poll(self):
        return self.enabled


class PersistentMainLoop:
    def __init__(self, control):
        self.control = control
        self.loop_alive = True
        self.was_enabled = True
        self.work_count = 0
        self.idle_count = 0
        self.pause_count = 0
        self.resume_count = 0

    def step(self):
        enabled = self.control.poll()
        if not enabled:
            if self.was_enabled:
                self.pause_count += 1
                self.was_enabled = False
            self.idle_count += 1
            return
        if not self.was_enabled:
            self.resume_count += 1
            self.was_enabled = True
        self.work_count += 1


def run_case(command_stop, command_start):
    control = FakeControl()
    main_loop = PersistentMainLoop(control)
    main_loop.step()
    assert main_loop.work_count == 1

    control.receive(command_stop)
    for _ in range(20):
        main_loop.step()
    assert main_loop.loop_alive
    assert main_loop.work_count == 1
    assert main_loop.pause_count == 1

    control.receive(command_start)
    main_loop.step()
    assert main_loop.work_count == 2
    assert main_loop.resume_count == 1

    # Repeated START frames must not create another instance.
    for _ in range(20):
        control.receive(command_start)
        main_loop.step()
    assert main_loop.resume_count == 1

    # The same loop must survive many STOP/START cycles.
    for _ in range(100):
        control.receive(command_stop)
        main_loop.step()
        control.receive(command_start)
        main_loop.step()
    assert main_loop.loop_alive
    assert main_loop.pause_count == 101
    assert main_loop.resume_count == 101


def load_serial_control():
    spec = importlib.util.spec_from_file_location("board_serial_control", SERIAL_SOURCE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.SerialControl


def new_parser(serial_control_type):
    control = serial_control_type.__new__(serial_control_type)
    control.enabled = True
    control.stop_requested = False
    control.command_seq = 0
    control._ascii_zero_pending = False
    control._reply_queue = []
    control._reply_dropped = 0
    control._state_lock = None
    return control


def test_real_parser_handles_binary_ascii_split_and_sticky_frames():
    serial_control_type = load_serial_control()

    for frames in (
        (b"\x00", b"\x01"),
        (b"00", b"01"),
        (b"00\r\n01\r\n",),
        (b"0001",),
        (b"0", b"0", b"0", b"1"),
    ):
        control = new_parser(serial_control_type)
        for frame in frames:
            control._consume(frame)
        assert control.enabled
        assert not control.stop_requested
        assert control.command_seq == 2, (frames, control.command_seq)
        assert control._reply_queue == [b"STOP\r\n", b"START\r\n"]


if __name__ == "__main__":
    run_case(b"\x00", b"\x01")
    run_case(b"00", b"01")
    run_case(b"00\r\n", b"01\r\n")
    test_real_parser_handles_binary_ascii_split_and_sticky_frames()
    print("UART STOP/START minimal test: PASS")
