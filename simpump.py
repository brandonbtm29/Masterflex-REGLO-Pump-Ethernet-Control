"""A pretend REGLO, for trying the app without a pump: type ``sim`` as the pump address.

It answers the same two assembly messages as the real drive (see protocol.py): a write of the
28-byte output block sets what it does, a read returns the 56-byte status. It starts in remote
mode, runs while the run bit is set, toggles remote mode on the falling edge of bit 2, clears
its volume counter on the falling edge of bit 3, and counts volume at the flow it was sent
(mL/min only; other units count as if they were mL/min). Nothing else of the real pump's
behaviour (its watchdog, the head) is copied. No Qt here.
"""

import struct
import threading
import time

import protocol as proto

MIN_FLOW, MAX_FLOW = 0.02, 14.69
TUBE = 18


class _Reply:
    def __init__(self, value=b"", error=None):
        self.value = value
        self.error = error


class SimulatedPump:
    """Stands in for pycomm3's driver: ``open``, ``close`` and ``generic_message``."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self.out = bytearray(proto.OUTPUT_SIZE)
        self.remote = True
        self.volume = 0.0
        self._t = clock()

    def open(self):
        return True

    def close(self):
        pass

    def _flow(self):
        return struct.unpack_from("<f", self.out, 8)[0]

    def _running(self):
        return self.remote and bool(self.out[0] & 1) and self._flow() > 0

    def _advance(self):
        now = self.clock()
        if self._running():
            self.volume += self._flow() * (now - self._t) / 60.0
        self._t = now

    def generic_message(self, service, class_code=b"", instance=0, attribute=b"", request_data=b"", **kw):
        with self._lock:
            self._advance()
            if service == b"\x10":  # write the output block
                new = bytearray(request_data[: proto.OUTPUT_SIZE].ljust(proto.OUTPUT_SIZE, b"\0"))
                old = self.out
                if old[0] >> proto.TOGGLE_REMOTE & 1 and not new[0] >> proto.TOGGLE_REMOTE & 1:
                    self.remote = not self.remote
                if old[0] >> proto.CLEAR_VOLUME & 1 and not new[0] >> proto.CLEAR_VOLUME & 1:
                    self.volume = 0.0
                self.out = new
                return _Reply()
            status = 1 | (2 if self._running() else 0) | (0x80 if self.remote else 0)
            data = bytearray(proto.INPUT_SIZE)
            struct.pack_into("<i", data, 0, status)
            data[5] = TUBE
            data[6] = self.out[6]
            struct.pack_into("<f", data, 8, self.volume)
            struct.pack_into("<f", data, 32, MIN_FLOW)
            struct.pack_into("<f", data, 36, self._flow() if self._running() else 0.0)
            struct.pack_into("<f", data, 40, MAX_FLOW)
            return _Reply(bytes(data))
