# -*- coding: utf-8 -*-
"""Persistent UART1 run/stop control for the K230 application.

The UART reader owns UART1 for the whole device uptime. The recognition
application calls poll()/notify_detection() and never opens UART1 itself.
Binary 0x00/0x01 and ASCII 00/01 commands are both accepted.
Fresh person/vehicle detections send binary 0x02 at most once every 8 seconds.
"""

import time

try:
    import _thread
except BaseException:
    _thread = None

try:
    from machine import FPIOA, UART
except BaseException:
    FPIOA = None
    UART = None

UART_ID = 1
UART_TX_GPIO = 9
UART_RX_GPIO = 10
UART_BAUDRATE = 115200
INITIAL_ENABLED = True
CMD_STOP = 0x00
CMD_START = 0x01
DETECTION_MESSAGE = b"\x02"
DETECTION_INTERVAL_MS = 8000
RECONNECT_DELAY_MS = 1000
CLOSE_WAIT_MS = 300
REPLY_QUEUE_LIMIT = 32
CONTROL_LOG_PATH = "/sdcard/rear_vehicle/control.log"


class SerialControl:
    def __init__(self, start_reader=True):
        # Recognition starts enabled after power-on. After that, only received
        # 0x00/0x01 commands may change the state, including across reconnects.
        self.enabled = INITIAL_ENABLED
        # These fields are only published by the UART reader.  The main loop
        # reads them but never opens/closes UART1 or performs work in this
        # thread.  stop_requested is non-terminal: START clears it again.
        self.stop_requested = not INITIAL_ENABLED
        self.command_seq = 0
        self._last_detection_sent_ms = None
        self._uart = None
        self._closed = False
        self._reader_thread = None
        self._reader_done = True
        self._ascii_zero_pending = False
        # The blocking reader thread never prints, writes files, or transmits.
        # It only appends short ACK frames here.  poll(), which runs in the
        # permanent recognition loop, drains the queue and writes UART1 TX.
        self._reply_queue = []
        self._reply_dropped = 0
        try:
            self._state_lock = _thread.allocate_lock()
        except BaseException:
            self._state_lock = None

        if FPIOA is None or UART is None or _thread is None:
            print("UART1 control unavailable: machine UART or _thread missing")
            return

        # Map GPIO9/GPIO10 and open UART1 immediately after reset.  The reader
        # may be deferred until camera/display initialization is complete,
        # because a blocking UART thread started too early can disturb media
        # startup on some CanMV K230 firmware builds.
        self._open_uart()
        if start_reader:
            self._start_reader()

    def start_reader(self):
        return self._start_reader()

    def _start_reader(self):
        if self._closed or self._reader_thread is not None or _thread is None:
            return self._reader_thread is not None
        try:
            self._reader_done = False
            self._reader_thread = _thread.start_new_thread(self._reader_loop, ())
            print("UART1 control thread active")
            return True
        except BaseException as error:
            self._reader_done = True
            self._reader_thread = None
            self._drop_uart()
            print("UART1 control thread failed:", error)
            return False

    def _open_uart(self):
        if self._closed or self._uart is not None:
            return self._uart is not None
        try:
            fpioa = FPIOA()
            fpioa.set_function(UART_TX_GPIO, FPIOA.UART1_TXD)
            fpioa.set_function(UART_RX_GPIO, FPIOA.UART1_RXD)
            uart = UART(
                UART_ID,
                baudrate=UART_BAUDRATE,
                bits=8,
                parity=0,
                stop=0,
            )
            self._uart = uart
            self._log("UART1 ready: TX=GPIO9 RX=GPIO10 baud=115200 8N1")
            return True
        except BaseException as error:
            self._uart = None
            self._log("UART1 open failed; retrying: {}".format(error))
            return False

    def _log(self, message):
        line = "[{}] {}".format(time.ticks_ms(), message)
        print(line)
        try:
            with open(CONTROL_LOG_PATH, "a") as fp:
                fp.write(line + "\n")
        except BaseException:
            pass

    def _drop_uart(self):
        uart = self._uart
        self._uart = None
        if uart is not None:
            try:
                uart.deinit()
            except BaseException:
                pass

    def _send_reply(self, payload):
        uart = self._uart
        if uart is not None:
            try:
                written = uart.write(payload)
                label = payload.decode("ascii").strip()
                self._log("UART1 ACK sent: {} bytes={}".format(label, written))
                return True
            except BaseException as error:
                self._log("UART1 ACK failed: {}".format(error))
        return False

    def _queue_reply_locked(self, enabled):
        payload = b"START\r\n" if enabled else b"STOP\r\n"
        if len(self._reply_queue) >= REPLY_QUEUE_LIMIT:
            # Preserve the newest state when commands arrive faster than the
            # main loop can drain them.  Normal operation drains every 20 ms.
            self._reply_queue.pop(0)
            self._reply_dropped += 1
        self._reply_queue.append(payload)

    def notify_detection(self, detected, now_ms=None):
        """Send one shared, rate-limited detection message from the main loop."""
        if not detected or not self.enabled or self._closed:
            return False
        uart = self._uart
        if uart is None:
            return False
        if now_ms is None:
            now_ms = time.ticks_ms()
        if self._last_detection_sent_ms is not None:
            if time.ticks_diff(now_ms, self._last_detection_sent_ms) < DETECTION_INTERVAL_MS:
                return False
        try:
            if uart.write(DETECTION_MESSAGE) != len(DETECTION_MESSAGE):
                return False
        except BaseException as error:
            self._log("UART1 detection send failed: {}".format(error))
            return False
        self._last_detection_sent_ms = now_ms
        self._log("UART1 detection sent: HEX 02")
        return True

    def _set_enabled(self, enabled):
        lock = self._state_lock
        if lock is not None:
            lock.acquire()
        try:
            self.enabled = enabled
            self.stop_requested = not enabled
            self.command_seq += 1
            self._queue_reply_locked(enabled)
        finally:
            if lock is not None:
                lock.release()
        # Do not print, write files, or transmit here.  This method runs in the
        # dedicated receiver thread and must return immediately to read UART.

    def _consume(self, data):
        for value in data:
            if value == CMD_START:
                self._ascii_zero_pending = False
                self._set_enabled(True)
                continue
            if value == CMD_STOP:
                self._ascii_zero_pending = False
                self._set_enabled(False)
                continue

            if value == 0x30:
                if self._ascii_zero_pending:
                    self._ascii_zero_pending = False
                    self._set_enabled(False)
                else:
                    self._ascii_zero_pending = True
            elif value == 0x31 and self._ascii_zero_pending:
                self._ascii_zero_pending = False
                self._set_enabled(True)
            elif value not in (0x0A, 0x0D, 0x20, 0x09):
                self._ascii_zero_pending = False

    def _reader_loop(self):
        try:
            while not self._closed:
                if self._uart is None:
                    if not self._open_uart():
                        time.sleep_ms(RECONNECT_DELAY_MS)
                        continue
                try:
                    # This firmware's UART stream has no any() method or poll
                    # ioctl. A dedicated thread may safely block on one byte
                    # without delaying camera capture or inference.
                    data = self._uart.read(1)
                    if data:
                        self._consume(data)
                    else:
                        time.sleep_ms(5)
                except BaseException as error:
                    if not self._closed:
                        self._log("UART1 read failed; reconnecting: {}".format(error))
                    self._drop_uart()
                    if not self._closed:
                        time.sleep_ms(RECONNECT_DELAY_MS)
        finally:
            self._drop_uart()
            self._reader_done = True
            self._reader_thread = None

    def poll(self):
        # The reader thread updates this flag immediately. The main loop calls
        # poll() once per frame while running and every 20 ms while stopped.
        if not self._closed and self._reader_thread is None:
            self._start_reader()

        replies = []
        dropped = 0
        lock = self._state_lock
        if lock is not None:
            lock.acquire()
        try:
            enabled = self.enabled
            while self._reply_queue:
                replies.append(self._reply_queue.pop(0))
            dropped = self._reply_dropped
            self._reply_dropped = 0
        finally:
            if lock is not None:
                lock.release()

        # UART TX and logging happen outside the receiver thread and outside
        # the state lock.  A slow serial peer therefore cannot stop RX parsing.
        if dropped:
            self._log("UART1 ACK queue dropped {} old replies".format(dropped))
        for payload in replies:
            self._send_reply(payload)
        return enabled

    def close(self):
        self._closed = True
        self._drop_uart()
        deadline = time.ticks_ms() + CLOSE_WAIT_MS
        while not self._reader_done:
            if time.ticks_diff(deadline, time.ticks_ms()) <= 0:
                break
            time.sleep_ms(10)
        self._reader_thread = None
