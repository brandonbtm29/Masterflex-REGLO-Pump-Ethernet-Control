"""The pretend pump that "sim" connects to."""

import struct

import protocol as proto
import simpump


class Clock:
    t = 0.0

    def __call__(self):
        return self.t


def write(pump, out):
    pump.generic_message(b"\x10", request_data=bytes(out))


def read(pump):
    return proto.decode_status(pump.generic_message(b"\x0e").value)


def test_it_runs_counts_and_toggles_like_the_drive():
    clock = Clock()
    pump = simpump.SimulatedPump(clock)
    out = bytearray(proto.OUTPUT_SIZE)
    struct.pack_into("<f", out, 8, 0.25)
    proto.set_bit(out, proto.RUN, True)
    write(pump, out)
    st = read(pump)
    assert st.running and st.remote and st.ok and st.flow == 0.25
    clock.t = 600  # 10 min at 0.25 mL/min
    assert round(read(pump).cum_volume, 3) == 2.5
    for bit in (proto.CLEAR_VOLUME, proto.TOGGLE_REMOTE):  # both act on a 1-to-0 transition
        proto.set_bit(out, bit, True)
        write(pump, out)
        proto.set_bit(out, bit, False)
        write(pump, out)
    st = read(pump)
    assert st.cum_volume == 0 and not st.remote and not st.running  # local mode: ignores the run bit


def test_sim_as_the_address_connects_to_it(window, qapp):
    import time

    window.ip_entry.setText("sim")
    window.connect()
    for _ in range(50):
        qapp.processEvents()
        if window.connected:
            break
        time.sleep(0.02)
    try:
        assert window.connected and isinstance(window.plc, simpump.SimulatedPump)
    finally:
        window.polling = False
        window.connected = False
