# -*- coding: utf-8 -*-
"""K230 power-on supervisor for UART control and recognition."""

import gc
import os
import sys
import time


APP_DIR = "/sdcard/rear_vehicle"
APP_MODULE = "rear_vehicle_yolo11"
RESTART_DELAY_MS = 2000
STOP_WAIT_MS = 20
START_SETTLE_MS = 500
SUPERVISOR_LOG_PATH = APP_DIR + "/supervisor.log"
BOOT_ERROR_PATHS = (
    "/sdcard/boot_error.txt",
    APP_DIR + "/boot_error.txt",
)


def _write_boot_error(error):
    message = "{}: {}\n".format(type(error).__name__, error)
    for path in BOOT_ERROR_PATHS:
        try:
            with open(path, "w") as fp:
                fp.write(message)
            return
        except BaseException:
            pass


def _clear_boot_error():
    for path in BOOT_ERROR_PATHS:
        try:
            os.remove(path)
        except BaseException:
            pass


def _exists(path):
    try:
        os.stat(path)
        return True
    except BaseException:
        return False


# Allow the SD card, camera and audio codec to finish initializing after power-on.
try:
    time.sleep_ms(1200)
except AttributeError:
    time.sleep(1.2)

sys.path.insert(0, APP_DIR)

from serial_control import SerialControl


_control = None
_start_attempt = 0


def _log(message):
    line = "[{}] {}".format(time.ticks_ms(), message)
    print(line)
    try:
        with open(SUPERVISOR_LOG_PATH, "a") as fp:
            fp.write(line + "\n")
    except BaseException:
        pass


def _get_control(start_reader=True):
    global _control
    if _control is None:
        _control = SerialControl(start_reader=start_reader)
        _log("persistent UART1 controller started")
    elif start_reader:
        _control.start_reader()
    return _control


def _reset_stale_media():
    """Clear native media state left by an IDE/VM soft reset.

    A CanMV soft reboot resets Python globals but may leave the K230 sensor and
    VB pools allocated.  Cleanup is best-effort and is safe on a cold boot.
    """
    try:
        from media.sensor import Sensor
        Sensor.deinit()
    except BaseException:
        pass
    try:
        from media.display import Display
        Display.deinit()
    except BaseException:
        pass
    try:
        from media.media import MediaManager
        MediaManager.deinit(force=True)
    except BaseException:
        pass
    gc.collect()
    time.sleep_ms(300)

try:
    _log("BOOT: /sdcard/main.py supervisor entered")
    _reset_stale_media()
    # Configure FPIOA + UART1 before starting the camera, but defer the blocking
    # reader thread until the media pipeline is ready.
    _get_control(start_reader=False)
    while True:
        try:
            if not _exists(APP_DIR):
                raise OSError("missing application directory: " + APP_DIR)
            if not _exists(APP_DIR + "/" + APP_MODULE + ".py"):
                raise OSError("missing application: " + APP_DIR + "/" + APP_MODULE + ".py")

            _start_attempt += 1
            _log("AUTOSTART: starting rear vehicle recognition attempt={}".format(_start_attempt))
            _clear_boot_error()
            gc.collect()
            _reset_stale_media()
            time.sleep_ms(START_SETTLE_MS)
            app = __import__(APP_MODULE)
            # app.main() is a permanent loop. UART STOP/START only pauses and
            # resumes that loop; returning here means a real failure/IDE exit.
            app.main(control=_control)
            _log("application returned unexpectedly; restarting after cleanup")
        except KeyboardInterrupt:
            raise
        except BaseException as error:
            _log("AUTOSTART ERROR: {}: {}".format(type(error).__name__, error))
            _write_boot_error(error)
            _get_control(start_reader=True)
        gc.collect()
        time.sleep_ms(RESTART_DELAY_MS)
finally:
    if _control is not None:
        _control.close()

