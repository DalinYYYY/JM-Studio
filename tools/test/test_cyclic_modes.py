"""Cyclic payload, sender, session and panel regressions; no CAN hardware."""
import math
import os
from pathlib import Path
import struct
import sys
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from PyQt6.QtWidgets import QApplication
from core.motor_client import JmClient
from jmproto import get_registry, JmCmd, TopFsm, RunState, JmTlmBit, parse_telemetry
from jmproto.cyclic import pack_setpoint, pack_pvt_point, validate_period
from jmproto.crc16 import crc16_calc
from transport.base import Transport
from transport.can_transport import CanTransport, can_get_cmd, can_get_motor_id
from ui.panels.motion_panel import MotionPanel
from transport.virtual_engine.virtual_transport import VirtualTransport


def reject(action):
    try:
        action()
    except (ValueError, OverflowError):
        return
    raise AssertionError('invalid cyclic input accepted')


def test_payloads():
    reg = get_registry()
    assert reg.pack_command(JmCmd.ETHERCAT_CSP, {'pos': 0.25}) == struct.pack('<f', 0.25)
    assert reg.pack_command(JmCmd.ETHERCAT_CSP, {'pos': 0.25, 'vel_ff': -2}) == struct.pack('<ff', 0.25, -2)
    assert pack_setpoint(JmCmd.ETHERCAT_CSV, {'vel': -3, 'acc': 2}) == struct.pack('<ff', -3, 2)
    assert pack_setpoint(JmCmd.ETHERCAT_CST, {'torque': 1, 'slope': 3}) == struct.pack('<ff', 1, 3)
    for invalid in (math.nan, math.inf, -math.inf, 1e39):
        reject(lambda: pack_setpoint(JmCmd.ETHERCAT_CSP, {'pos': invalid}))
    reject(lambda: pack_setpoint(JmCmd.ETHERCAT_CSV, {'vel': 1, 'acc': 0}))
    for invalid in (0, 20, 100, math.nan, math.inf):
        reject(lambda: validate_period(invalid))
    assert pack_pvt_point({'pos': 1, 'vel': 0, 'dt_ms': 0, 'seq': 0, 'flags': 1}) == struct.pack('<ffHBB', 1, 0, 0, 0, 1)
    reject(lambda: pack_pvt_point({'vel': 1, 'dt_ms': 100, 'seq': 1, 'flags': 2}))
    reject(lambda: pack_pvt_point({'dt_ms': 0.5, 'seq': 1, 'flags': 0}))
    mask = JmTlmBit.STATE | JmTlmBit.CYCLIC | JmTlmBit.DEBUG
    data = struct.pack('<H4BBB6H2f', mask, 5, 57, 86, 1, 2, 86,
                       123, 4, 5, 6, 7, 8, 12.5, -3.25)
    fb, filled = parse_telemetry(data)
    assert fb.cyclic == dict(state=2, mode=86, rx=123, drop=4, timeout=5,
                             underrun=6, age_ms=7, sync=8)
    assert fb.debug == (12.5, -3.25) and fb.run_state == RunState.CYCLIC_POSITION
    fb, filled = parse_telemetry(data[:15])
    assert 'cyclic' not in filled and 'debug' not in filled


class FakeBus:
    def __init__(self):
        self.frames = []

    def send(self, message, timeout):
        self.frames.append((can_get_motor_id(message.arbitration_id),
                            can_get_cmd(message.arbitration_id), bytes(message.data), time.perf_counter()))


def test_sender():
    tp = CanTransport()
    tp._bus, tp._running, tp._motor_id = FakeBus(), True, 7
    assert not tp.start_cyclic(JmCmd.PVT, b'1234', 1)
    assert not tp.start_cyclic(JmCmd.ETHERCAT_CSP, struct.pack('<f', math.nan), 1)
    assert not tp.start_cyclic(JmCmd.ETHERCAT_CSV, b'12345', 1)
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSV, struct.pack('<f', 1), 8)
    time.sleep(0.035)
    assert not tp.set_motor_id(9)
    assert tp.update_cyclic(struct.pack('<f', 2))
    time.sleep(0.02)
    tp.stop_cyclic()
    frames = tp._bus.frames
    commands = [item for item in frames if item[1] == JmCmd.ETHERCAT_CSV]
    assert len(commands) >= 3 and all(item[0] == 7 for item in commands)
    assert commands[1][3] - commands[0][3] >= 0.004  # no duplicated first send
    assert commands[-1][2] == struct.pack('<f', 2)
    assert all(frames[index][1] == JmCmd.SYNC and frames[index][0] == 0
               for index in range(1, len(frames), 2))
    count = len(frames)
    time.sleep(0.012)
    assert len(frames) == count and not tp.get_cyclic_stats()['running']
    tp._bus.frames.clear()
    assert tp.start_cyclic_group({1: (JmCmd.ETHERCAT_CSP, struct.pack('<f', 0)),
                                  2: (JmCmd.ETHERCAT_CST, struct.pack('<f', 0))}, 5)
    time.sleep(0.024)
    tp.stop_cyclic()
    frames = tp._bus.frames
    assert len(frames) >= 6
    for start in range(0, len(frames) - 2, 3):
        assert [frame[0] for frame in frames[start:start + 3]] == [1, 2, 0]
        assert frames[start + 2][1] == JmCmd.SYNC
    tp._send_cyclic_frame = lambda *_args: False
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSV, struct.pack('<f', 1), 1)
    time.sleep(0.03)
    assert not tp.get_cyclic_stats()['running'] and tp.get_cyclic_stats()['failed'] == 3
    tp.stop_cyclic()
    tp._running = False


def test_pvt_can_framing():
    tp = CanTransport()
    frames = []
    tp._write_msg = lambda message: frames.append(message) or True
    payload = pack_pvt_point({'pos': 0.1, 'vel': 0, 'dt_ms': 1000, 'seq': 1, 'flags': 2})
    assert tp._send_multi(JmCmd.PVT, payload, 7)
    assert len(frames) == 2 and [message.data[0] for message in frames] == [0, 0x81]
    joined = b''.join(bytes(message.data[1:]) for message in frames)
    assert joined == payload + struct.pack('<H', crc16_calc(payload))
    tp._fd_mode = True
    frames.clear()
    assert tp._send_single(JmCmd.PVT, payload, 7)
    assert len(frames) == 1 and frames[0].is_fd and len(frames[0].data) == 12


class Loopback(Transport):
    def __init__(self):
        super().__init__()
        self.running, self.sent, self.stop_count = False, [], 0
        self.reply = True

    def is_open(self):
        return True

    def send(self, cmd, payload=b''):
        self.sent.append((int(cmd), bytes(payload)))
        if self.reply:
            self.frame_received.emit(int(cmd), b'\x00')
        return True

    def start_cyclic(self, cmd, payload, period_ms, node_id=None):
        self.running = True
        return self.send(cmd, payload)

    def stop_cyclic(self):
        self.running = False
        self.stop_count += 1

    def update_cyclic(self, payload):
        return self.running

    def get_cyclic_stats(self):
        return {'running': self.running}


def test_client():
    tp = Loopback()
    client = JmClient(tp)
    started = []
    client.cyclic_started.connect(started.append)
    assert client.start_cyclic_mode(JmCmd.ETHERCAT_CSV, {'vel': 1})
    assert client.cyclic_active_cmd == JmCmd.ETHERCAT_CSV and started == [JmCmd.ETHERCAT_CSV]
    assert not client._cyclic_ack_timer.isActive()  # synchronous ACK cannot be lost
    assert client.send_command(JmCmd.STOP)
    assert not tp.running and client.cyclic_active_cmd is None
    assert client.start_cyclic_mode(JmCmd.ETHERCAT_CST, {'torque': 0})
    tp.connected.emit(False)
    assert not tp.running and client.cyclic_active_cmd is None
    assert client.start_cyclic_mode(JmCmd.ETHERCAT_CST, {'torque': 0})
    tp.running = False
    client._cyclic_poll()
    assert client.cyclic_active_cmd is None and tp.sent[-1][0] == JmCmd.STOP
    assert client.start_cyclic_mode(JmCmd.ETHERCAT_CSP, {'pos': 0})
    client.state_updated.emit(int(TopFsm.FAULT), 0, 0, 0)
    assert not tp.running and client.cyclic_active_cmd is None
    assert client.start_pvt_trajectory([{'pos': 0, 'vel': 0, 'dt_ms': 0},
                                        {'pos': 1, 'vel': 0, 'dt_ms': 1000}])
    assert client.cyclic_active_cmd == JmCmd.PVT and client._cyclic_pending is None
    assert client.cyclic_stats()['pvt_confirmed'] == 2
    pvt = [body for cmd, body in tp.sent if cmd == JmCmd.PVT]
    assert [struct.unpack('<ffHBB', body)[-2:] for body in pvt] == [(0, 1), (1, 2)]
    client.cmd_stop()
    tp.reply = False
    assert client.start_cyclic_mode(JmCmd.ETHERCAT_CSV, {'vel': 0})
    client._cyclic_ack_timeout()
    assert not tp.running and tp.sent[-1][0] == JmCmd.STOP


def test_panel():
    panel = MotionPanel(get_registry(), mode_subset=[JmCmd.ETHERCAT_CSP, JmCmd.PVT])
    index = panel._combo_mode.findData(int(JmCmd.ETHERCAT_CSP))
    assert index >= 0
    panel._combo_mode.setCurrentIndex(index)
    panel.set_cyclic_pending(JmCmd.ETHERCAT_CSP)
    assert not panel._combo_mode.isEnabled() and not panel._btn_send.isEnabled()
    assert panel._btn_stop_cyclic.isEnabled()
    panel.set_cyclic_running(True)
    assert panel._btn_send.isEnabled() and panel._btn_stop_cyclic.isEnabled()
    panel.set_cyclic_running(False)
    assert panel._combo_mode.isEnabled()
    starts = []
    panel.start_cyclic.connect(lambda *args: starts.append(args))
    panel._on_send()
    assert not starts and '反馈位置' in panel._cyclic_status.text()
    panel.set_current_pos(0.125)
    panel._on_send()
    assert starts[0][1]['pos'] == 0.125
    assert panel._field_widgets['pos'].value() == 0.125
    panel._combo_mode.setCurrentIndex(panel._combo_mode.findData(int(JmCmd.PVT)))
    pvt = []
    panel.start_pvt.connect(pvt.append)
    panel._on_send()
    assert pvt[0][0]['pos'] == 0.125 and pvt[0][-1]['vel'] == 0
    panel.close()


def test_virtual_session():
    tp = VirtualTransport()
    client = JmClient(tp)
    tp.open()
    client.cmd_enable()
    QApplication.processEvents()
    assert client.start_cyclic_mode(JmCmd.ETHERCAT_CSV, {'vel': 0})
    QApplication.processEvents()
    assert client.cyclic_active_cmd == JmCmd.ETHERCAT_CSV
    for _ in range(5):
        tp._on_cyclic_tick()
    state = tp._resp.on_command(JmCmd.READ_STATE, b'')[0][1]
    client._on_frame(JmCmd.READ_STATE, state)
    assert state[1] == RunState.CYCLIC_VELOCITY and state[2] == JmCmd.ETHERCAT_CSV
    assert client.cyclic_active_cmd == JmCmd.ETHERCAT_CSV
    assert tp._resp.on_command(JmCmd.ETHERCAT_CSV, struct.pack('<f', 0)) == []
    client.cmd_stop()
    QApplication.processEvents()
    # The twin does not simulate the C PVT queue; it must reject, never fake ACK.
    assert not client.start_pvt_trajectory([{'pos': 0, 'vel': 0, 'dt_ms': 0},
                                           {'pos': 0.1, 'vel': 0, 'dt_ms': 1000}]) or client._cyclic_pending == JmCmd.PVT
    QApplication.processEvents()
    assert client.cyclic_active_cmd is None and client._cyclic_pending is None
    client.close()


if __name__ == '__main__':
    app = QApplication.instance() or QApplication([])
    for test in (test_payloads, test_sender, test_pvt_can_framing, test_client, test_panel, test_virtual_session):
        test()
        print(f'PASS {test.__name__}')
