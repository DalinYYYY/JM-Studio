"""Real serial transport/session, fake byte stream only. Never opens a COM port."""
import ast
from contextlib import contextmanager
import math
import os
from pathlib import Path
import struct
import sys
import threading
import time

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from PyQt6.QtWidgets import QApplication
from core.motor_client import JmClient
from jmproto import FrameCodec, FrameDecoder, JmCmd, JmErr, get_registry
from transport.serial_transport import SerialTransport
from ui.panels.motion_panel import MotionPanel


class FakeSerial:
    def __init__(self, baudrate=2000000):
        self.is_open, self.baudrate = True, baudrate
        self.writes, self.incoming = [], bytearray()
        self.backlog, self.fail, self.short = 0, False, False
        self.reply = None
        self.decoder = FrameDecoder()
        self.inside = threading.Lock()
        self.entered = self.release = None

    @contextmanager
    def access(self):
        assert self.inside.acquire(blocking=False), 'concurrent serial handle access'
        try:
            yield
        finally:
            self.inside.release()

    @property
    def in_waiting(self):
        with self.access():
            return len(self.incoming)

    @property
    def out_waiting(self):
        with self.access():
            return self.backlog

    def read(self, count):
        with self.access():
            data = bytes(self.incoming[:count])
            del self.incoming[:count]
            return data

    def write(self, data):
        with self.access():
            if self.entered is not None:
                self.entered.set()
                assert self.release.wait(1)
            if self.fail:
                raise OSError('injected cable/write failure')
            if self.short:
                return len(data)-1
            self.writes.append(bytes(data))
            for cmd, _payload in self.decoder.feed(data):
                if cmd != JmCmd.SYNC and self.reply is not None:
                    self.incoming.extend(FrameCodec.pack(cmd, bytes([self.reply])))
            return len(data)

    def close(self):
        with self.access():
            self.is_open = False


def setup(baudrate=2000000, threaded=False):
    transport = SerialTransport()
    transport._ser, transport._running = FakeSerial(baudrate), True
    if not threaded:
        transport.start = lambda: None
    return transport


def decode(transport):
    return list(FrameDecoder().feed(b''.join(transport._ser.writes)))


def tick(transport, now=None):
    with transport._io_lock:
        return transport._service_cyclic_locked(transport._cyclic_deadline if now is None else now)


def pump(predicate, timeout=1):
    end = time.perf_counter()+timeout
    while not predicate() and time.perf_counter() < end:
        QApplication.processEvents()
        time.sleep(.001)
    assert predicate(), 'Qt/serial session did not reach the expected state'


def test_validation_and_bandwidth():
    tp = setup()
    for cmd,payload,period,node in (
        (JmCmd.PVT,b'1234',1,None),
        (JmCmd.ETHERCAT_CSP,struct.pack('<f',math.nan),1,None),
        (JmCmd.ETHERCAT_CSV,b'12345',1,None),
        (JmCmd.ETHERCAT_CSV,struct.pack('<ff',1,0),1,None),
        (JmCmd.ETHERCAT_CST,struct.pack('<f',0),1,7),
        (JmCmd.ETHERCAT_CSP,struct.pack('<f',0),100,None)):
        assert not tp.start_cyclic(cmd,payload,period,node)
    tp = setup(115200)
    assert not tp.start_cyclic(JmCmd.ETHERCAT_CSP,struct.pack('<f',0),1)
    assert '带宽不足' in tp.get_cyclic_stats()['last_error'] and not tp._ser.writes
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSP,struct.pack('<f',0),2.5)
    assert not tp.update_cyclic(struct.pack('<ff',1,0))  # larger frame cannot fit
    tp.stop_cyclic()


def test_latest_value_sync_and_deadlines():
    for cmd in (JmCmd.ETHERCAT_CSP,JmCmd.ETHERCAT_CSV,JmCmd.ETHERCAT_CST):
        tp = setup()
        assert tp.start_cyclic(cmd,struct.pack('<f',0),2)
        start = tp._cyclic_deadline
        assert not tick(tp,start)
        for value in (.1,.2,.3):
            assert tp.update_cyclic(struct.pack('<f',value))
        assert not tick(tp,start+.002)
        assert len(tp._ser.writes) == 2
        frames = decode(tp)
        assert [c for c,_ in frames] == [cmd,JmCmd.SYNC,cmd,JmCmd.SYNC]
        assert frames[2][1] == struct.pack('<f',.3)
        assert [b for c,b in frames if c==JmCmd.SYNC] == [b'\0',b'\1']
        assert not tick(tp,start+.0111)  # skip four expired 2 ms slots
        assert len(tp._ser.writes) == 3 and tp.get_cyclic_stats()['missed'] == 3
        assert tp._cyclic_deadline > start+.0111
        assert not tp.update_cyclic(struct.pack('<f',math.inf))
        assert not tp.start_cyclic(cmd,struct.pack('<f',0),2)
        tp.stop_cyclic()
        count = len(tp._ser.writes)
        assert not tick(tp,start+.015) and len(tp._ser.writes)==count
        assert not tp.update_cyclic(struct.pack('<f',1))


def test_sync_counter_wrap_and_reconnect():
    tp = setup()
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSP,struct.pack('<f',0),1)
    start = tp._cyclic_deadline
    for i in range(258):
        tick(tp,start+i*.001+.0000001)
    sync = [b[0] for c,b in decode(tp) if c==JmCmd.SYNC]
    assert sync == list(range(256))+[0,1]
    tp.close()
    assert not tp.get_cyclic_stats()['running']
    assert not tp.start_cyclic(JmCmd.ETHERCAT_CSP,struct.pack('<f',0),1)
    tp._ser, tp._running = FakeSerial(), True
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSP,struct.pack('<f',0),1)
    tick(tp)
    assert decode(tp)[-1] == (JmCmd.SYNC,b'\0')
    tp.stop_cyclic()


def test_write_backlog_failure_and_watchdog():
    for kind in ('fail','short','backlog'):
        tp = setup()
        assert tp.start_cyclic(JmCmd.ETHERCAT_CSV,struct.pack('<f',0),2)
        setattr(tp._ser,kind,True)
        for _ in range(3):
            tick(tp)
        stats = tp.get_cyclic_stats()
        assert not stats['running'] and stats['failed']==3
        assert '连续失败' in stats['last_error']
        if kind=='backlog':
            assert [c for c,_ in decode(tp)]==[JmCmd.STOP]
        count=len(tp._ser.writes)
        tick(tp)
        assert len(tp._ser.writes)==count
    tp=setup()
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSV,struct.pack('<f',0),2)
    start=tp._cyclic_deadline
    tick(tp,start)
    assert tick(tp,start+.021)
    assert not tp.get_cyclic_stats()['running']
    assert [c for c,_ in decode(tp)]==[JmCmd.ETHERCAT_CSV,JmCmd.SYNC,JmCmd.STOP]


def test_stop_serializes_inflight_write():
    tp=setup()
    assert tp.start_cyclic(JmCmd.ETHERCAT_CSP,struct.pack('<f',0),2)
    tp._ser.entered, tp._ser.release = threading.Event(), threading.Event()
    writer=threading.Thread(target=tick,args=(tp,))
    writer.start()
    assert tp._ser.entered.wait(1)
    finished=threading.Event()
    def stop():
        tp.stop_cyclic()
        finished.set()
    stopper=threading.Thread(target=stop)
    stopper.start()
    assert not finished.wait(.01)
    tp._ser.release.set()
    writer.join(1); stopper.join(1)
    assert finished.is_set()
    tp._ser.entered=None
    assert tp.send(JmCmd.STOP)
    tick(tp)
    assert [c for c,_ in decode(tp)]==[JmCmd.ETHERCAT_CSP,JmCmd.SYNC,JmCmd.STOP]


def test_real_worker_ack_rx_update_and_stop():
    tp=setup(threaded=True)
    tp._ser.reply=0
    client=JmClient(tp)
    try:
        assert client.start_cyclic_mode(JmCmd.ETHERCAT_CSP,{'pos':0},5)
        pump(lambda: client.cyclic_active_cmd==JmCmd.ETHERCAT_CSP)
        assert client.update_cyclic_mode({'pos':.01})
        pump(lambda: any(c==JmCmd.ETHERCAT_CSP and b==struct.pack('<f',.01) for c,b in decode(tp)))
        assert client.send_command(JmCmd.STOP)
        assert client.cyclic_active_cmd is None and not tp.get_cyclic_stats()['running']
        count=len(tp._ser.writes)
        time.sleep(.012)
        assert len(tp._ser.writes)==count
    finally:
        client.stop()


def test_session_rejection_timeout_and_error_display():
    tp=setup(115200)
    client=JmClient(tp)
    assert not client.start_cyclic_mode(JmCmd.ETHERCAT_CSP,{'pos':0},1)
    assert '带宽不足' in client.cyclic_last_error
    # Execute the actual small UI handler without opening the whole application.
    tree=ast.parse((ROOT/'ui/main_window.py').read_text(encoding='utf-8-sig'))
    fn=next(n for n in ast.walk(tree) if isinstance(n,ast.FunctionDef) and n.name=='_on_cyclic_start')
    namespace={}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[fn],type_ignores=[])),'cyclic-ui','exec'),namespace)
    panel=MotionPanel(get_registry(),mode_subset=[JmCmd.ETHERCAT_CSP])
    class Window:
        _client=client
        _motion_panel=panel
        def _ensure_open(self): return True
    namespace['_on_cyclic_start'](Window(),JmCmd.ETHERCAT_CSP,{'pos':0},1)
    assert '带宽不足' in panel._cyclic_status.text()
    assert '周期位置 CSP' in panel._combo_mode.currentText()
    panel.close()
    for reply in (int(JmErr.STATE_DENY),None):
        tp=setup(threaded=True)
        tp._ser.reply=reply
        client=JmClient(tp)
        stopped=[]
        client.cyclic_stopped.connect(stopped.append)
        try:
            assert client.start_cyclic_mode(JmCmd.ETHERCAT_CSV,{'vel':0},5)
            if reply is not None:
                pump(lambda: bool(stopped))
                assert '被拒绝' in stopped[-1] and client.cyclic_last_error==stopped[-1]
            else:
                ticked=tp.get_cyclic_stats()['sent']
                pump(lambda: tp.get_cyclic_stats()['sent']>ticked)
                client._cyclic_ack_timeout()
                assert 'ACK超时' in stopped[-1]
            assert client.cyclic_active_cmd is None and not tp.get_cyclic_stats()['running']
        finally:
            client.stop()


def test_pvt_serial_ack_preload():
    tp=setup(threaded=True)
    tp._ser.reply=0
    client=JmClient(tp)
    try:
        client.start()
        assert client.start_pvt_trajectory([{'pos':0,'vel':0,'dt_ms':0},
                                           {'pos':.1,'vel':0,'dt_ms':1000}])
        pump(lambda: client.cyclic_active_cmd==JmCmd.PVT)
        points=[b for c,b in decode(tp) if c==JmCmd.PVT]
        assert len(points)==2 and all(len(b)==12 for b in points)
        assert [struct.unpack('<ffHBB',b)[-2:] for b in points]==[(0,1),(1,2)]
        assert client.cyclic_stats()['pvt_confirmed']==2
        assert not tp.get_cyclic_stats()['running']  # preload once, no repeating the trajectory
        assert client.cmd_stop()
        assert decode(tp)[-1][0]==JmCmd.STOP
    finally:
        client.stop()


if __name__=='__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    app=QApplication.instance() or QApplication([])
    for test in (test_validation_and_bandwidth,test_latest_value_sync_and_deadlines,
                 test_sync_counter_wrap_and_reconnect,test_write_backlog_failure_and_watchdog,
                 test_stop_serializes_inflight_write,test_real_worker_ack_rx_update_and_stop,
                 test_session_rejection_timeout_and_error_display,test_pvt_serial_ack_preload):
        test()
        print('PASS',test.__name__)
