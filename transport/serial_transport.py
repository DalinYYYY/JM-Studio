"""
串口传输实现: 基于 pyserial + QThread 异步收发

关键约束(踩过的坑, 勿改):
- 单一 _io_lock 串行化对 self._ser 的所有访问(read/write/close), 否则主线程发送与
  工作线程接收并发操作同一句柄, 在 Windows 上触发底层访问冲突导致进程段错误崩溃。
- _alive(线程生命周期) 与 _running(串口打开) 双标志分离: 线程在整个程序存活, 串口未开时
  空转休眠, 连接/断开无需重建线程。
- 打开串口时复位 FrameDecoder, 清除残留半帧。
- CRC 为 CRC16-XMODEM(jmproto.frame 内置), 必须与固件一致。
"""

import threading
import math
import struct
import time
from typing import Optional

import serial
import serial.tools.list_ports

from jmproto import FrameCodec, FrameDecoder
from jmproto.cyclic import CYCLIC_CMDS, pack_setpoint, validate_period
from jmproto.cmd_def import JmCmd
from .base import Transport


class SerialTransport(Transport):
    """串口传输"""

    name = "serial"
    _READ_TIMEOUT_S = 0.001
    _IDLE_WAIT_S = 0.0005
    _CLOSED_WAIT_S = 0.01
    _WRITE_TIMEOUT_S = 0.02

    def __init__(self):
        super().__init__()
        self._ser: Optional[serial.Serial] = None
        self._decoder = FrameDecoder()
        self._alive = False     # 线程存活标志(线程生命周期)
        self._running = False   # 串口打开标志(收发使能)
        self._io_lock = threading.Lock()  # 串行化所有句柄访问
        self._thread: Optional[threading.Thread] = None
        self._wake_event = threading.Event()
        # All session state shares _io_lock with reads/writes. There is no TX
        # queue: each due cycle takes the latest complete target and one SYNC.
        self._cyclic_packet = b''
        self._cyclic_cmd = None
        self._cyclic_period_s = 0.001
        self._cyclic_deadline = 0.0
        self._cyclic_counter = 0
        self._cyclic_failures = 0
        self._cyclic_last_send = None
        self._cyclic_stats = {'running': False, 'sent': 0, 'failed': 0,
                              'missed': 0, 'last_error': ''}

    # ---------------- 线程生命周期 ----------------

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._alive = True
        self._thread = threading.Thread(target=self._run, name="SerialRx", daemon=True)
        self._thread.start()

    def stop(self):
        self.close()
        self._alive = False
        self._wake_event.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    # ---------------- 链路操作 ----------------
    def open(self, port: str = "", baudrate: int = 115200, **_) -> bool:
        self.stop_cyclic()
        try:
            if self._ser and self._ser.is_open:
                # 静默关闭旧连接, 不发 connected(False) 避免状态闪烁
                with self._io_lock:
                    self._running = False
                    try:
                        self._ser.close()
                    except Exception:
                        pass
                self._wake_event.set()
            ser = serial.Serial(
                port=port,
                baudrate=baudrate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=self._READ_TIMEOUT_S,
                write_timeout=self._WRITE_TIMEOUT_S,
            )
            with self._io_lock:
                self._ser = ser
                self._decoder.reset()
                self.reset_stats()
                self._running = True
            self._wake_event.set()
            self.connected.emit(True)
            return True
        except Exception as e:
            self.error_occurred.emit(f"串口打开失败: {e}")
            return False

    def close(self):
        was_running = self._running
        with self._io_lock:
            self._stop_cyclic_locked('串口连接已关闭' if was_running else '')
            self._running = False
            if self._ser and self._ser.is_open:
                try:
                    self._ser.close()
                except Exception:
                    pass
        self._wake_event.set()
        if was_running:
            self.connected.emit(False)

    def is_open(self) -> bool:
        return self._ser is not None and self._ser.is_open and self._running

    def send(self, cmd: int, payload: bytes = b'') -> bool:
        frame = FrameCodec.pack(cmd, payload)
        with self._io_lock:
            try:
                if not (self._ser and self._ser.is_open and self._running):
                    return False
                written = self._ser.write(frame)
                self.tx_bytes += written
                if written != len(frame):
                    return False
                self.tx_frames += 1
                self._wake_event.set()
                return True
            except Exception:
                return False

    # ---------------- 周期发送（与接收共用单个 I/O 线程） ----------------
    @staticmethod
    def _cyclic_payload(cmd, payload):
        if cmd not in CYCLIC_CMDS or len(payload) not in (4, 8):
            raise ValueError('串口周期载荷须为 CSP/CSV/CST 的 4 或 8 字节数据')
        names = {JmCmd.ETHERCAT_CSP: ('pos', 'vel_ff'),
                 JmCmd.ETHERCAT_CSV: ('vel', 'acc'),
                 JmCmd.ETHERCAT_CST: ('torque', 'slope')}[cmd]
        values = struct.unpack('<f' if len(payload) == 4 else '<ff', payload)
        return pack_setpoint(cmd, dict(zip(names, values)))

    def start_cyclic(self, cmd: int, payload: bytes, period_ms: float,
                     node_id: int | None = None) -> bool:
        try:
            period = validate_period(period_ms) * 0.001
            payload = self._cyclic_payload(cmd, payload)
            if node_id is not None:
                raise ValueError('串口周期会话不支持 CAN 节点寻址')
            packet = FrameCodec.pack(cmd, payload)
            with self._io_lock:
                if not (self._running and self._ser and self._ser.is_open):
                    raise ValueError('串口未连接')
                if self._cyclic_stats['running']:
                    return False
                # 8N1 wire time; reserve headroom for ordinary TX commands.
                required = (len(packet) + len(FrameCodec.pack(JmCmd.SYNC, b'\x00'))) * 10
                minimum_ms = required / self._ser.baudrate / 0.8 * 1000
                if period * 1000 < minimum_ms:
                    raise ValueError(f'串口带宽不足：当前波特率需周期≥{math.ceil(minimum_ms*10)/10:.1f} ms；请增大周期或提高波特率')
                self._cyclic_packet = packet
                self._cyclic_cmd = int(cmd)
                self._cyclic_period_s = period
                self._cyclic_deadline = time.perf_counter()
                self._cyclic_counter = self._cyclic_failures = 0
                self._cyclic_last_send = None
                self._cyclic_stats = dict(running=True, sent=0, failed=0, missed=0,
                    period_ms=period_ms, last_error='', max_lateness_ms=0.0)
        except (ValueError, TypeError, OverflowError, struct.error) as exc:
            with self._io_lock:
                self._cyclic_stats['last_error'] = str(exc)
            return False
        self.start()
        self._wake_event.set()
        return True

    def update_cyclic(self, payload: bytes) -> bool:
        with self._io_lock:
            if not self._cyclic_stats['running']:
                return False
            try:
                packet = FrameCodec.pack(self._cyclic_cmd,
                    self._cyclic_payload(self._cyclic_cmd, payload))
                required = (len(packet) + len(FrameCodec.pack(JmCmd.SYNC, b'\x00'))) * 10
                if required / self._ser.baudrate > self._cyclic_period_s * 0.8:
                    return False
            except (ValueError, TypeError, OverflowError, struct.error):
                return False
            self._cyclic_packet = packet
        self._wake_event.set()
        return True

    def _stop_cyclic_locked(self, reason=''):
        self._cyclic_stats['running'] = False
        self._cyclic_packet = b''
        self._cyclic_cmd = None
        if reason:
            self._cyclic_stats['last_error'] = reason

    def stop_cyclic(self):
        # Wait for any in-flight write; no cyclic frame may follow this return.
        with self._io_lock:
            self._stop_cyclic_locked()
        self._wake_event.set()

    def get_cyclic_stats(self) -> dict:
        with self._io_lock:
            return dict(self._cyclic_stats)

    def _service_cyclic_locked(self, now):
        if not self._cyclic_stats['running'] or now < self._cyclic_deadline:
            return ''
        if self._cyclic_last_send is not None and now - self._cyclic_last_send > 0.020:
            reason = '串口周期断流超过 20 ms，已停止，请重新启动'
            self._stop_cyclic_locked(reason)
            self._send_stop_locked()
            return reason
        lateness = now - self._cyclic_deadline
        self._cyclic_stats['max_lateness_ms'] = max(
            self._cyclic_stats['max_lateness_ms'], lateness * 1000)
        skipped = int(lateness / self._cyclic_period_s)
        self._cyclic_stats['missed'] += skipped
        # Keep the absolute phase and skip expired slots instead of catching up.
        self._cyclic_deadline += (skipped + 1) * self._cyclic_period_s
        try:
            if self._ser.out_waiting:
                raise serial.SerialTimeoutException('串口发送缓冲未排空')
            packet = self._cyclic_packet + FrameCodec.pack(JmCmd.SYNC, bytes([self._cyclic_counter]))
            written = self._ser.write(packet)
            self.tx_bytes += written
            if written != len(packet):
                raise serial.SerialTimeoutException('串口周期帧写入不完整')
            self.tx_frames += 2
            self._cyclic_counter = (self._cyclic_counter + 1) & 255
            self._cyclic_stats['sent'] += 1
            self._cyclic_last_send = now
            self._cyclic_failures = 0
        except (serial.SerialException, OSError) as exc:
            self._cyclic_stats['failed'] += 1
            self._cyclic_failures += 1
            if self._cyclic_failures >= 3:
                reason = f'串口周期发送连续失败：{exc}'
                self._stop_cyclic_locked(reason)
                self._send_stop_locked()
                return reason
        return ''

    def _send_stop_locked(self):
        # Best effort; firmware watchdog remains effective on a broken link.
        try:
            stop = FrameCodec.pack(JmCmd.STOP)
            written = self._ser.write(stop)
            self.tx_bytes += written
            if written == len(stop):
                self.tx_frames += 1
        except (serial.SerialException, OSError):
            pass

    # ---------------- 后台收循环 ----------------
    def _run(self):
        while self._alive:
            data = b''
            cyclic_wait = None
            cyclic_error = ''
            try:
                if self._running and self._ser and self._ser.is_open:
                    # 持锁内只做最小句柄访问(读), 解帧/emit 放锁外
                    with self._io_lock:
                        if self._ser and self._ser.is_open and self._running:
                            cyclic_error = self._service_cyclic_locked(time.perf_counter())
                            n = self._ser.in_waiting
                            if n > 0:
                                data = self._ser.read(n)
                            elif not self._cyclic_stats['running']:
                                first = self._ser.read(1)
                                if first:
                                    n = self._ser.in_waiting
                                    data = first + (self._ser.read(n) if n > 0 else b'')
                            if data:
                                self.rx_bytes += len(data)
                            if self._cyclic_stats['running']:
                                cyclic_wait = max(0, self._cyclic_deadline-time.perf_counter())
                    if cyclic_error:
                        self.error_occurred.emit(cyclic_error)
                    if data:
                        for cmd, payload in self._decoder.feed(data):
                            self.rx_frames += 1
                            self.frame_received.emit(cmd, bytes(payload))
                    if cyclic_wait is not None:
                        # CPython's high-resolution sleep on Windows; bounded so
                        # stop/update/RX remain responsive without a busy spin.
                        time.sleep(min(cyclic_wait, self._IDLE_WAIT_S))
                    elif not data:
                        self._wake_event.wait(self._IDLE_WAIT_S)
                        self._wake_event.clear()
                else:
                    self._wake_event.wait(self._CLOSED_WAIT_S)
                    self._wake_event.clear()
            except serial.SerialException as e:
                self.error_occurred.emit(f"串口异常: {e}")
                self.close()
                self._wake_event.wait(self._CLOSED_WAIT_S)
                self._wake_event.clear()
            except Exception as e:
                self.stop_cyclic()
                self.error_occurred.emit(f"未知错误: {e}")
                self._wake_event.wait(self._CLOSED_WAIT_S)
                self._wake_event.clear()

    # ---------------- 工具 ----------------
    @staticmethod
    def list_ports() -> list:
        """列出可用串口: [(device, description), ...]"""
        ports = []
        for p in serial.tools.list_ports.comports():
            ports.append((p.device, f"{p.description} ({p.hwid})"))
        return ports
