"""Exercise the real UART detection sender without K230 hardware."""

import importlib.util
from pathlib import Path


ROOT = Path(__file__).parents[1]
TICKS_PERIOD = 1 << 30


class FakeTime:
    now = 0

    def ticks_ms(self):
        return self.now

    def ticks_diff(self, left, right):
        half = TICKS_PERIOD // 2
        return (left - right + half) % TICKS_PERIOD - half


class FakeUART:
    def __init__(self):
        self.writes = []
        self.result = 1
        self.error = None

    def write(self, payload):
        if self.error is not None:
            raise self.error
        self.writes.append(payload)
        return self.result


def test_sender(source):
    spec = importlib.util.spec_from_file_location("serial_detection_test", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.time = clock = FakeTime()
    # Avoid opening hardware or spawning a reader on the host.
    module.FPIOA = None
    control = module.SerialControl(start_reader=False)
    control._log = lambda _message: None
    uart = control._uart = FakeUART()

    assert not control.notify_detection(False, 0)
    assert control.notify_detection(True, 0)  # First frame, even at tick zero.
    assert uart.writes == [b"\x02"]
    for now in (1, 500, 7999):
        assert not control.notify_detection(True, now)
    assert not control.notify_detection(False, 8000)
    assert control.notify_detection(True, 8000)
    assert uart.writes == [b"\x02", b"\x02"]

    # STOP suppresses notifications; START must not bypass the shared interval.
    control._consume(b"\x00")
    assert not control.notify_detection(True, 16000)
    control._consume(b"\x01")
    assert not control.notify_detection(True, 15999)
    assert control.notify_detection(True, 16000)
    assert control._reply_queue == [b"STOP\r\n", b"START\r\n"]

    # Missing UART, short writes and exceptions must not consume the interval.
    control._uart = None
    assert not control.notify_detection(True, 24000)
    control._uart = uart
    for result in (None, 0):
        uart.result = result
        assert not control.notify_detection(True, 24000)
    uart.error = OSError("disconnected")
    assert not control.notify_detection(True, 24000)
    uart.error = None
    uart.result = 1
    assert control._last_detection_sent_ms == 16000
    assert control.notify_detection(True, 24000)

    # MicroPython tick rollover and the default clock path.
    control._last_detection_sent_ms = TICKS_PERIOD - 4000
    assert not control.notify_detection(True, 3999)
    clock.now = 4000
    assert control.notify_detection(True)
    control._closed = True
    assert not control.notify_detection(True, 12000)


if __name__ == "__main__":
    for source in (
        ROOT / "board" / "serial_control.py",
        ROOT / "package" / "rear_vehicle_320" / "serial_control.py",
        ROOT / "package" / "rear_vehicle_320_tuned" / "rear_vehicle" / "serial_control.py",
    ):
        test_sender(source)
    print("UART detection HEX 02 / 8-second interval: PASS (board and packages)")
