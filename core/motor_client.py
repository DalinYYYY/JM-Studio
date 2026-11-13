"""
高层电机客户端: 传输无关的命令下发 + 应答分发 + 遥测

JmClient 持有一个 Transport(串口或 CAN), 订阅其 frame_received 做业务分发,
向 UI 暴露高层信号。命令打包基于 jmproto.registry, 新增命令无需改本文件。
"""

import copy
import secrets
import struct

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

import jmproto as jp
from jmproto import JmCmd, JmErr, codec
from jmproto import smoothstart
from jmproto import fault_diag
from jmproto import profile_config as pc
from jmproto import position_config as position
from jmproto import cyclic
from jmproto.registry import validate_motion_values
from jmproto.cmd_def import MOTOR_INFO_SAVE_FLAG_FLASH, MAGIC_STORAGE_ERASE
from transport.base import Transport

# 危险操作命令集合: 发送前需 UI 二次确认
# 标定启动 / Flash 保存 / 恢复出厂 / 清除故障 / 配置重置等不可逆或高风险操作
DANGER_CMDS = {
    JmCmd.CALIB_LEVEL1: "L1 标定启动",
    JmCmd.CALIB_LEVEL2: "L2 标定启动",
    JmCmd.CALIB_LEVEL3: "L3 标定启动",
    JmCmd.CALIB_LEVEL4: "L4 标定启动",
    JmCmd.CALIB_LEVEL5: "L5 标定启动",
    JmCmd.CALIB_LEVEL6: "L6 标定启动",
    JmCmd.CALIB_LEVEL7: "L7 标定启动",
    JmCmd.CLEAR_FAULT: "故障清除",
    JmCmd.FACTORY_RESET: "恢复出厂设置",
    JmCmd.PARAM_SAVE: "参数保存到 Flash",
    JmCmd.PARAM_RESET: "参数重置",
    JmCmd.MOTOR_INFO_SAVE: "电机配置保存到 Flash",
    JmCmd.MOTOR_INFO_RESET: "电机配置恢复默认",
    JmCmd.MOTOR_INFO_RECALIB_RESET: "清除标定状态",
    JmCmd.MOTOR_INFO_ERASE: "固化清零(擦除EEPROM全部参数)",
    JmCmd.SET_CAN_ID: "设置 CAN 地址(重启生效)",
    JmCmd.SOFT_RESET: "软件复位(设备重启)",
}


class JmClient(QObject):
    """关节电机高层通信客户端"""

    # ---- 高层信号 ----
    feedback_updated = pyqtSignal(object)              # FeedbackData(可能部分字段)
    position_sample_received = pyqtSignal(float)       # fresh position only, not cached merges
    state_updated = pyqtSignal(int, int, int, int)     # top_fsm, run_state, ctrl_mode, enable
    ack_received = pyqtSignal(int)                     # cmd
    position_config_received = pyqtSignal(int, int, float)  # op, flags, value(rad)
    nack_received = pyqtSignal(int, int)               # cmd, err_code
    dev_info_received = pyqtSignal(int, int, bytes)    # hw_ver, fw_ver, uid
    can_id_set_result = pyqtSignal(int, bool)          # new_id, restart_required
    can_node_selected = pyqtSignal(int)                # selected target node
    can_node_discovered = pyqtSignal(int, int, int, bytes, int)  # source_id, hw, fw, uid, reported_id
    can_di_discovered = pyqtSignal(int, bytes, int)    # source_id, di56, guard
    can_di_set_result = pyqtSignal(int, bytes, int)    # source_id, di56, status
    can_di_identify_result = pyqtSignal(int, bytes, int)  # source_id, di56, status
    dev_name_received = pyqtSignal(str)
    param_read_result = pyqtSignal(int, int, object)   # param_id, type, value_bytes
    motor_info_read_result = pyqtSignal(int, int, object)   # param_id, type, value_bytes(固定4B)
    motor_info_read_bulk_result = pyqtSignal(int, list)     # start_id, [(param_id, value_bytes)...]
    calib_status_received = pyqtSignal(dict)           # 0x97 详细标定状态(parse_calib_status 结果)
    pid_autotune_result_received = pyqtSignal(dict)    # 0xA0 PID理论估计应答(parse_pid_autotune_ack 结果)
    pid_source_received = pyqtSignal(int, int, int)    # 0xA2 三环source状态(cur, vel, pos)
    pid_param_received = pyqtSignal(int, int, bytes)   # 0xA6 PID参数读取结果(ring, param_type, value4)
    smooth_cfg_received = pyqtSignal(int, object)      # 0xA4 缓启配置读取结果(param_id, SmoothConfig整块或4B值)
    fault_summary_received = pyqtSignal(object)        # 0xAA 故障摘要(FaultSummary)
    fault_detail_received = pyqtSignal(int, int, object)  # 0xAB 故障详情(ftype, idx, FaultRecord)
    trace_config_received = pyqtSignal(object)      # 0xB9 TRACE 配置应答
    trace_data_received = pyqtSignal(object)         # 0xBA TRACE 主动批量数据
    cyclic_started = pyqtSignal(int)                 # 周期同步首帧ACK后的模式CMD
    cyclic_starting = pyqtSignal(int)
    cyclic_stats_updated = pyqtSignal(dict)
    cyclic_stopped = pyqtSignal(str)                 # 周期同步停止原因
    bode_sweep_ack_received = pyqtSignal(object)    # 0x76 启动/停止应答
    profile_config_received = pyqtSignal(object)     # 0x5F 配置读回/提交状态
    profile_config_status = pyqtSignal(str)
    raw_frame = pyqtSignal(int, bytes)                 # cmd, payload(RX 入口, 日志面板格式化)
    tx_frame = pyqtSignal(int, bytes)                  # cmd, payload(TX 入口, 日志面板格式化)

    connected = pyqtSignal(bool)
    error_occurred = pyqtSignal(str)

    def __init__(self, transport: Transport):
        super().__init__()
        self._tp = transport
        self._reg = jp.get_registry()
        self._tp.frame_received.connect(self._on_frame)
        self._tp.addressed_frame_received.connect(self._on_addressed_frame)
        self._tp.connected.connect(self.connected)
        self._tp.connected.connect(self._profile_on_link)
        self._tp.error_occurred.connect(self.error_occurred)
        # 合并反馈状态: 各 READ_*/TELEMETRY 帧按 filled_fields 增量合并,
        # 让 UI 拿到的是累积完整的 FeedbackData (避免部分帧字段覆盖为默认0)
        self._last_feedback = jp.FeedbackData()
        self._zero_refresh_timer = QTimer(self)
        self._zero_refresh_timer.setSingleShot(True)
        self._zero_refresh_timer.setInterval(1500)
        self._zero_refresh_timer.timeout.connect(self._refresh_zero_after_reset)
        # 固件协议版本 (major, minor): 0xD0 28B 扩展应答携带, 旧固件/未查询为 None。
        # v1.4+ 才支持 0x76 十二B偏置扫频载荷与速度闭环扫频模式。
        self.fw_proto_version = None
        # 0xAB 详情请求上下文(应答不回显 type/idx, 发送时记录, 应答时携带)
        self._fault_detail_pending = None
        # 危险命令二次确认回调: UI 层注入, 签名 (cmd, payload) -> bool
        # None 表示无 UI 注入, 直接发送(用于脚本/无 GUI 场景)
        self._confirm_cb = None
        self._profile_timer = QTimer(self)
        self._profile_timer.setSingleShot(True)
        self._profile_timer.setInterval(1500)
        self._profile_timer.timeout.connect(self._profile_timeout)
        self._profile_pending = None
        self._profile_cache = {}
        self._profile_revision = 0
        self._profile_seq = 0
        self._profile_token = secrets.randbelow(0xFFFF) + 1
        self._profile_unsupported = False
        # 周期同步会话：pending 等待首帧 ACK，active 为已激活模式
        self._cyclic_pending = None
        self._cyclic_cmd = None
        self._cyclic_last_error = ''
        self._pvt_payloads = []
        self._pvt_next = 0
        self._pvt_confirmed = 0
        self._cyclic_ack_timer = QTimer(self)
        self._cyclic_ack_timer.setSingleShot(True)
        self._cyclic_ack_timer.setInterval(500)
        self._cyclic_ack_timer.timeout.connect(self._cyclic_ack_timeout)
        self.ack_received.connect(self._cyclic_on_ack)
        self.nack_received.connect(self._cyclic_on_nack)
        self.connected.connect(self._cyclic_on_link)
        self.state_updated.connect(self._cyclic_on_state)
        self._cyclic_watch_timer = QTimer(self)
        self._cyclic_watch_timer.setInterval(100)
        self._cyclic_watch_timer.timeout.connect(self._cyclic_poll)

    @property
    def registry(self):
        return self._reg

    @property
    def transport(self):
        return self._tp

    def set_confirm_callback(self, cb):
        """注入危险命令二次确认回调, 签名: cb(cmd: int, payload: bytes) -> bool。
        传 None 可清除回调(用于脚本/无 GUI 场景)。"""
        self._confirm_cb = cb

    def set_transport(self, transport: Transport):
        """切换底层传输(如 串口<->虚拟引擎), 切换对 UI 透明。"""
        if transport is self._tp:
            return
        self.stop_cyclic_mode(send_stop=False)
        old = self._tp
        try:
            old.stop()
        except Exception:
            pass
        for sig, slot in ((old.frame_received, self._on_frame),
                          (old.addressed_frame_received, self._on_addressed_frame),
                          (old.connected, self.connected),
                          (old.connected, self._profile_on_link),
                          (old.error_occurred, self.error_occurred)):
            try:
                sig.disconnect(slot)
            except Exception:
                pass
        self._tp = transport
        self._profile_on_link(False)
        # 重置累积反馈, 避免旧设备数据混入新连接
        self._last_feedback = jp.FeedbackData()
        transport.frame_received.connect(self._on_frame)
        transport.addressed_frame_received.connect(self._on_addressed_frame)
        transport.connected.connect(self.connected)
        transport.connected.connect(self._profile_on_link)
        transport.error_occurred.connect(self.error_occurred)
        transport.start()

    # ---------------- 链路 ----------------
    def start(self):
        self._tp.start()

    def stop(self):
        self._tp.stop()

    def open(self, **cfg) -> bool:
        return self._tp.open(**cfg)

    def close(self):
        self.stop_cyclic_mode(send_stop=False)
        self._profile_on_link(False)
        self._tp.close()

    def is_open(self) -> bool:
        return self._tp.is_open()

    # ---------------- 统一发送(含 TX 日志) ----------------
    def _send(self, cmd: int, payload: bytes = b'') -> bool:
        if cmd in (JmCmd.IDLE, JmCmd.ESTOP, JmCmd.DISABLE, JmCmd.STOP,
                   JmCmd.HOLD, JmCmd.BRAKE, JmCmd.SOFT_RESET):
            self._profile_cancel()
        # 危险命令二次确认: DANGER_CMDS 中的命令发送前需 UI 确认
        # 无 _confirm_cb 时直接发送(脚本/无 GUI 场景), 保持向后兼容
        if cmd in DANGER_CMDS and self._confirm_cb is not None:
            try:
                if not self._confirm_cb(cmd, payload):
                    desc = DANGER_CMDS.get(cmd, f"cmd=0x{cmd:02X}")
                    self.error_occurred.emit(f"已取消危险操作: {desc}")
                    return False
            except Exception as e:
                # 回调异常不阻塞发送, 仅记录日志
                self.error_occurred.emit(f"确认回调异常(忽略, 继续发送): {e}")
        if cmd in (JmCmd.IDLE, JmCmd.ESTOP, JmCmd.DISABLE, JmCmd.STOP,
                   JmCmd.HOLD, JmCmd.BRAKE, JmCmd.SOFT_RESET):
            self.stop_cyclic_mode(reason='控制指令已停止周期发送')
        ok = self._tp.send(cmd, payload)
        if ok:
            if cmd == JmCmd.SOFT_RESET:
                self._profile_on_link(False)
                self._zero_refresh_timer.start()
            self.tx_frame.emit(cmd, payload)
        return ok

    # ---------------- 数据驱动命令 ----------------
    def send_command(self, cmd: int, values: dict = None) -> bool:
        """按 registry 规格打包并发送任意命令"""
        if cmd in pc.PROFILE_FIELDS:
            return self.send_motion_command(cmd, values or {})
        payload = self._reg.pack_command(cmd, values or {})
        return self._send(cmd, payload)

    # ---- 轮廓模式：0x5F 原子配置 + 读回，随后发送单帧控制 ----
    def _profile_on_link(self, _connected):
        self._zero_refresh_timer.stop()
        if not _connected:
            self._clear_position_zero_cache()
        self._profile_timer.stop()
        self._profile_pending = None
        self._profile_cache.clear()
        self._profile_revision = 0
        self._profile_seq = secrets.randbelow(255)
        self._profile_unsupported = False

    def _profile_cancel(self):
        self._profile_timer.stop()
        self._profile_pending = None

    def _profile_fail(self, reason: str):
        self._profile_cancel()
        self._profile_cache.clear()
        self._profile_revision = 0
        self.error_occurred.emit(f"轮廓配置失败，运动指令未发送：{reason}")

    def _profile_timeout(self):
        pending = self._profile_pending
        if pending is not None:
            self._profile_fail(f"0x5F {pending['phase']} 等待应答超时")

    def _profile_request(self, payload: bytes) -> bool:
        if not self._send(JmCmd.PROFILE_CONFIG, payload):
            self._profile_fail('0x5F 发送失败')
            return False
        self._profile_timer.start()
        return True

    def _profile_send_short(self, cmd: int, values: dict) -> bool:
        if cmd == JmCmd.PP:
            self._profile_seq = self._profile_seq % 255 + 1
            payload = pc.pack_short(cmd, values, self._profile_revision, self._profile_seq)
        else:
            payload = pc.pack_short(cmd, values)
        return self._send(cmd, payload)

    def send_motion_command(self, cmd: int, values: dict) -> bool:
        """PP 总用 0x5F+8B；经典 CAN 的 PV/PT/JOG 用配置后短帧。"""
        cmd = JmCmd(cmd)
        if cmd not in pc.PROFILE_FIELDS:
            self._profile_cancel()
            return self._send(cmd, self._reg.pack_command(cmd, values))
        validate_motion_values(cmd, values)
        # 松开点动必须先于任何尚未完成的参数事务生效。
        if cmd == JmCmd.JOG and int(values['dir']) == 0:
            self._profile_cancel()
            if self._tp.name == 'can' and not getattr(self._tp, 'fd_mode', False):
                return self._profile_send_short(cmd, values)
            return self._send(cmd, self._reg.pack_command(cmd, values))
        if cmd != JmCmd.PP and not (self._tp.name == 'can' and
                                    not getattr(self._tp, 'fd_mode', False)):
            self._profile_cancel()
            return self._send(cmd, self._reg.pack_command(cmd, values))
        if self._profile_unsupported:
            self.error_occurred.emit('下位机不支持 0x5F；请更新固件后再发送轮廓模式')
            return False
        settings = pc.settings_for(cmd, values)
        pending = self._profile_pending
        if pending is not None:
            if pending['cmd'] == cmd and pending['settings'] == settings:
                pending['values'] = dict(values)  # 按键仍按住时，只保留最新目标
                return True
            self.error_occurred.emit('轮廓参数配置尚未完成，请稍后再发新的模式目标')
            return False
        if self._profile_cache.get(cmd) == settings and (
                cmd != JmCmd.PP or self._profile_revision != 0):
            return self._profile_send_short(cmd, values)
        self._profile_token = self._profile_token % 0xFFFF + 1
        self._profile_pending = {
            'cmd': cmd, 'values': dict(values), 'settings': settings,
            'token': self._profile_token, 'phase': 'write', 'index': 0,
            'revision': 0,
        }
        field, raw = settings[0]
        return self._profile_request(pc.pack_write(field, self._profile_token, raw))

    def _profile_reply(self, payload: bytes):
        try:
            reply = pc.parse_reply(payload)
        except ValueError as exc:
            self._profile_fail(str(exc))
            return
        self.profile_config_received.emit(reply)
        pending = self._profile_pending
        if pending is None:
            return  # 手动 STATUS/READ 或先前已取消的事务
        phase = pending['phase']
        token = pending['token']
        settings = pending['settings']
        index = pending['index']
        if phase == 'write':
            field, _ = settings[index]
            if (reply['op'] != pc.WRITE or reply.get('field') != field or
                    reply.get('token') != token):
                self._profile_fail('WRITE 回显字段或事务号不匹配')
                return
            index += 1
            pending['index'] = index
            if index < len(settings):
                field, raw = settings[index]
                self._profile_request(pc.pack_write(field, token, raw))
            else:
                pending['phase'] = 'commit'
                self._profile_request(pc.pack_commit(token))
        elif phase == 'commit':
            revision = reply.get('revision', 0)
            if (reply['op'] != pc.COMMIT or reply.get('token') != token or
                    revision == 0):
                self._profile_fail('COMMIT 回显事务号或版本无效')
                return
            pending['revision'] = revision
            pending['phase'] = 'read'
            pending['index'] = 0
            self._profile_request(pc.pack_read(settings[0][0]))
        elif phase == 'read':
            field, raw = settings[index]
            if (reply['op'] != pc.READ or reply.get('field') != field or
                    reply.get('revision') != pending['revision'] or
                    reply.get('value') != raw):
                self._profile_fail('READ 回读值或版本不匹配')
                return
            index += 1
            pending['index'] = index
            if index < len(settings):
                self._profile_request(pc.pack_read(settings[index][0]))
            else:
                cmd, values = pending['cmd'], pending['values']
                self._profile_revision = pending['revision']
                self._profile_cache[cmd] = settings
                self._profile_cancel()
                self.profile_config_status.emit(
                    f"0x5F 参数已确认，版本 {self._profile_revision}；发送 {cmd.name} 控制帧")
                if not self._profile_send_short(cmd, values):
                    self.error_occurred.emit(f'{cmd.name} 控制帧发送失败')

    def query_profile_config(self, field: int) -> bool:
        if self._profile_pending is not None:
            return False
        return self._send(JmCmd.PROFILE_CONFIG, pc.pack_read(field))

    def query_profile_status(self) -> bool:
        if self._profile_pending is not None:
            return False
        return self._send(JmCmd.PROFILE_CONFIG, bytes((pc.STATUS,)))

    # ---------------- 周期同步模式(CSP/CSV/CST) ----------------
    @property
    def cyclic_active_cmd(self):
        return self._cyclic_cmd

    @property
    def cyclic_last_error(self):
        return self._cyclic_last_error

    def start_cyclic_mode(self, cmd: int, values: dict, period_ms: float = 1.0,
                          node_id: int | None = None) -> bool:
        """启动周期会话；首帧等待 ACK，成功后发 cyclic_started。"""
        self._cyclic_last_error = ''
        cmd = JmCmd(cmd)
        if cmd not in (JmCmd.ETHERCAT_CSP, JmCmd.ETHERCAT_CSV, JmCmd.ETHERCAT_CST):
            self._cyclic_last_error = '仅 CSP/CSV/CST 支持周期同步会话'
            self.error_occurred.emit(self._cyclic_last_error)
            return False
        if self._cyclic_cmd is not None or self._cyclic_pending is not None:
            self._cyclic_last_error = '周期同步会话已在运行，请先停止'
            self.error_occurred.emit(self._cyclic_last_error)
            return False
        if not self.is_open():
            self._cyclic_last_error = '连接未打开'
            return False
        period_ms = cyclic.validate_period(period_ms)
        payload = self._reg.pack_command(cmd, values)
        if not payload:
            self._cyclic_last_error = '周期同步首帧载荷为空'
            self.error_occurred.emit(self._cyclic_last_error)
            return False
        # Register before starting: a loopback/backend can ACK synchronously.
        self._cyclic_pending = int(cmd)
        self._cyclic_ack_timer.start()
        self.cyclic_starting.emit(int(cmd))
        if not self._tp.start_cyclic(cmd, payload, period_ms, node_id):
            self._cyclic_last_error = self._tp.get_cyclic_stats().get('last_error') or '当前传输通道不支持周期同步，或周期线程启动失败'
            self.stop_cyclic_mode(reason=self._cyclic_last_error)
            self.error_occurred.emit(self._cyclic_last_error)
            return False
        self.tx_frame.emit(cmd, payload)
        if self._cyclic_pending is None and self._cyclic_cmd is None:
            return False
        self._cyclic_watch_timer.start()
        return True

    def start_pvt_trajectory(self, points: list) -> bool:
        """Preload 2..8 points, ACK each append; the final point holds at rest."""
        if not self.is_open() or self._cyclic_cmd is not None or self._cyclic_pending is not None:
            return False
        if not 2 <= len(points) <= 8:
            raise ValueError('PVT 调试轨迹需要 2~8 个点')
        payloads = []
        for index, point in enumerate(points):
            flags = cyclic.PVT_START if index == 0 else (cyclic.PVT_END if index == len(points) - 1 else 0)
            payloads.append(cyclic.pack_pvt_point({**point, 'seq': index, 'flags': flags}))
        self._pvt_payloads = payloads
        self._pvt_next = 1
        self._pvt_confirmed = 0
        self._cyclic_pending = int(JmCmd.PVT)
        self._cyclic_ack_timer.start()
        self.cyclic_starting.emit(int(JmCmd.PVT))
        if not self._send(JmCmd.PVT, payloads[0]):
            self.stop_cyclic_mode(send_stop=True, reason='PVT 首点发送失败')
            return False
        if self._cyclic_pending is None and self._cyclic_cmd is None:
            return False
        self._cyclic_watch_timer.start()
        return True

    def update_cyclic_mode(self, values: dict) -> bool:
        """覆盖下一周期目标值，不改变会话状态。"""
        cmd = self._cyclic_cmd or self._cyclic_pending
        if cmd is None:
            return False
        payload = self._reg.pack_command(JmCmd(cmd), values)
        return self._tp.update_cyclic(payload)

    def stop_cyclic_mode(self, send_stop: bool = False, reason: str = ''):
        """停止周期发送；可选随后发送 0x06 STOP 让电机渐停。"""
        was_active = self._cyclic_cmd is not None or self._cyclic_pending is not None
        self._cyclic_ack_timer.stop()
        self._cyclic_watch_timer.stop()
        self._cyclic_pending = None
        self._cyclic_cmd = None
        self._pvt_payloads = []
        self._pvt_next = 0
        self._tp.stop_cyclic()
        if was_active:
            self.cyclic_stopped.emit(reason)
        if send_stop and self.is_open():
            self.cmd_stop()

    def cyclic_stats(self) -> dict:
        stats = self._tp.get_cyclic_stats()
        stats['active_cmd'] = self._cyclic_cmd
        stats['pending_cmd'] = self._cyclic_pending
        stats['pvt_confirmed'] = self._pvt_confirmed
        stats['firmware'] = dict(self._last_feedback.cyclic)
        return stats

    def _cyclic_on_ack(self, cmd: int):
        if self._cyclic_pending is not None and cmd == self._cyclic_pending:
            if cmd == JmCmd.PVT:
                self._pvt_confirmed += 1
            if cmd == JmCmd.PVT and self._pvt_next < len(self._pvt_payloads):
                payload = self._pvt_payloads[self._pvt_next]
                self._pvt_next += 1
                self._cyclic_ack_timer.start()
                if not self._send(JmCmd.PVT, payload):
                    self.stop_cyclic_mode(send_stop=True, reason='PVT 点发送失败')
                return
            self._cyclic_ack_timer.stop()
            self._cyclic_cmd = self._cyclic_pending
            self._cyclic_pending = None
            self.cyclic_started.emit(self._cyclic_cmd)

    def _cyclic_on_nack(self, cmd: int, err_code: int):
        if cmd == self._cyclic_pending or cmd == self._cyclic_cmd:
            self._cyclic_last_error = f'首帧/会话被拒绝: 0x{err_code:02X}'
            self.stop_cyclic_mode(send_stop=cmd == JmCmd.PVT,
                                  reason=self._cyclic_last_error)
            self.error_occurred.emit(f'周期同步被拒绝，CMD=0x{cmd:02X}，错误码=0x{err_code:02X}')

    def _cyclic_ack_timeout(self):
        if self._cyclic_pending is not None:
            cmd = self._cyclic_pending
            self.stop_cyclic_mode(send_stop=True, reason='首帧ACK超时')
            self.error_occurred.emit(f'周期同步首帧 ACK 超时，CMD=0x{cmd:02X}，已停止发送')

    def _cyclic_on_link(self, connected):
        if not connected:
            self.stop_cyclic_mode(reason='连接已断开')

    def _cyclic_on_state(self, top, _run, mode, enabled):
        if self._cyclic_cmd is not None and (top != int(jp.TopFsm.RUN) or not enabled or mode != self._cyclic_cmd):
            self.stop_cyclic_mode(send_stop=top == int(jp.TopFsm.READY), reason='设备已退出周期运行')

    def _cyclic_poll(self):
        stats = self.cyclic_stats()
        self.cyclic_stats_updated.emit(stats)
        cmd = self._cyclic_cmd or self._cyclic_pending
        if cmd is not None and cmd != JmCmd.PVT and not stats.get('running'):
            self.stop_cyclic_mode(send_stop=True, reason=stats.get('last_error') or '周期发送已停止')

    # ---- 系统控制(无载荷) ----
    def cmd_enable(self):       return self._send(JmCmd.ENABLE)
    def cmd_disable(self):      return self._cyclic_control(JmCmd.DISABLE)
    def cmd_stop(self):         return self._cyclic_control(JmCmd.STOP)
    def cmd_idle(self):         return self._cyclic_control(JmCmd.IDLE)
    def cmd_hold(self):         return self._cyclic_control(JmCmd.HOLD)
    def cmd_brake(self):        return self._cyclic_control(JmCmd.BRAKE)

    def _cyclic_control(self, cmd):
        self.stop_cyclic_mode(reason='用户停止')
        return self._send(cmd)
    def cmd_estop(self):        return self._send(JmCmd.ESTOP)
    def cmd_clear_fault(self):  return self._send(JmCmd.CLEAR_FAULT)

    # ---- 反馈查询 ----
    def query_feedback(self):   return self._send(JmCmd.READ_FEEDBACK)
    def query_state(self):      return self._send(JmCmd.READ_STATE)
    def query_pos_vel(self):    return self._send(JmCmd.READ_POS_VEL)
    def query_bus(self):        return self._send(JmCmd.READ_BUS)

    def query_position_config(self):
        """查询 0x08 状态及配置零位，设备零位显示由应答更新。"""
        return self._send(JmCmd.POSITION_CONFIG, position.pack_request(position.STATUS))

    def _clear_position_zero_cache(self):
        """断开、换节点或复位时清除缓存显示，避免旧设备零位继续显示。"""
        self._last_feedback.device_zero = None
        self._last_feedback.filled_fields = tuple(
            field for field in self._last_feedback.filled_fields if field != 'device_zero')
        self.feedback_updated.emit(copy.copy(self._last_feedback))

    def _refresh_zero_after_reset(self):
        """复位等待期结束后回读零位；断开连接时不发送。"""
        if self.is_open():
            self.query_position_config()

    def set_current_position_zero(self):
        """设置当前位置为输出轴零位并持久化；GUI 确认和固件静止检查共同约束。"""
        return self._send(JmCmd.POSITION_CONFIG, position.pack_request(position.ZERO_CURRENT))

    def set_position_zero_at(self, old_position: float):
        """将旧坐标中的指定点(rad)设为零位并保存，供后续完整标定界面使用。"""
        return self._send(JmCmd.POSITION_CONFIG, position.pack_request(position.ZERO_AT, old_position))

    def restore_joint_position(self, known_position: float):
        """按已知输出轴位置(rad)选择圈号，不修改设备零位，也不是启动必需步骤。"""
        return self._send(JmCmd.POSITION_CONFIG, position.pack_request(position.RESTORE, known_position))

    def query_temperature(self):return self._send(JmCmd.READ_TEMPERATURE)
    def query_fault(self):      return self._send(JmCmd.READ_FAULT)
    def query_dq_current(self): return self._send(JmCmd.READ_DQ_CURRENT)
    def query_phase_current(self): return self._send(JmCmd.READ_PHASE_CURRENT)
    def query_multiturn(self):  return self._send(JmCmd.READ_MULTITURN)

    # ---- 设备信息 ----
    def query_dev_info(self):   return self._send(JmCmd.READ_DEV_INFO)
    def query_dev_name(self):   return self._send(JmCmd.READ_DEV_NAME)
    def heartbeat(self):        return self._send(JmCmd.HEARTBEAT)

    # ---- 参数读写 ----
    def param_read(self, param_id: int):
        return self._send(JmCmd.PARAM_READ, codec.wr_u16(param_id))

    def param_write(self, param_id: int, value: bytes):
        return self._send(JmCmd.PARAM_WRITE, codec.wr_u16(param_id) + value)

    def param_save(self):       return self._send(JmCmd.PARAM_SAVE)

    def param_reset(self, param_id: int = 0xFFFF):
        return self._send(JmCmd.PARAM_RESET, codec.wr_u16(param_id))

    # ---- 电机配置(motor_info)读写 0xE6~0xEB ----
    # 与0xE0-0xE5的运行时参数独立, 面向Flash/EEPROM持久化的硬件配置/校准数据。
    # 帧内 value 固定4字节, 上位机按 motor_info.csv 的 DataType 打包/解包。
    def motor_info_read(self, param_id: int):
        """读单个电机配置(0xE6): {param_id:u16}"""
        return self._send(JmCmd.MOTOR_INFO_READ, codec.wr_u16(param_id))

    def motor_info_write(self, param_id: int, value: bytes):
        """写单个电机配置(0xE7, RAM生效): {param_id:u16;value:nB}。
        v1.12: value 长度按参数类型(4B/u64参数8B)。需调 motor_info_save 固化。"""
        if len(value) not in (4, 8):
            self.error_occurred.emit(
                f"motor_info_write param_id={param_id} value长度{len(value)}非法, 已截断/补零")
            value = value[:8].ljust(4, b'\x00')
        return self._send(JmCmd.MOTOR_INFO_WRITE, codec.wr_u16(param_id) + value)

    def motor_info_read_bulk(self, start_id: int, count: int):
        """批量读电机配置(0xE8): {start_id:u16;count:u16}。块内连续ID有效, 跨块返回NACK。"""
        return self._send(JmCmd.MOTOR_INFO_READ_BULK,
                          codec.wr_u16(start_id) + codec.wr_u16(count))

    def motor_info_write_bulk(self, start_id: int, values: list):
        """批量写电机配置(0xE9): {start_id:u16;count:u16;value:u32[]}。
        values 为 4字节 bytes 列表, 数量即 count。块内连续ID有效。"""
        count = len(values)
        payload = codec.wr_u16(start_id) + codec.wr_u16(count)
        for v in values:
            if len(v) != 4:
                v = v[:4].ljust(4, b'\x00')
            payload += v
        return self._send(JmCmd.MOTOR_INFO_WRITE_BULK, payload)

    # ---- 缓启动渐变配置读写 0xA3/0xA4 ----
    # RAM 立即生效 + 镜像 motor_info(softstart PID 176~190), 需 0xEA 固化。
    def smooth_cfg_set(self, param_id: int, value):
        """写缓启配置字段(0xA3): {param_id:u8;value:4B}。value 为 int/float, 按 param_id 类型打包。"""
        return self._send(JmCmd.SMOOTH_CFG_SET, smoothstart.pack_set_request(param_id, value))

    def smooth_cfg_get(self, param_id: int):
        """读缓启配置(0xA4): {param_id:u8}。0xFF 读整块 60B。"""
        return self._send(JmCmd.SMOOTH_CFG_GET, smoothstart.pack_get_request(param_id))

    # ---- 故障管理诊断 0xAA/0xAB + 0xB0 ----
    # 故障使能掩码通过 motor_info PID 192/193/194 的通用读写通道处理。
    def fault_summary_get(self):
        """读故障摘要(0xAA): 无载荷, 应答 18B 走 fault_summary_received 信号。"""
        return self._send(JmCmd.FAULT_SUMMARY)

    def fault_detail_get(self, ftype: int, idx: int):
        """读故障详情(0xAB): {type:u8; idx:u8}, 应答 20B 走 fault_detail_received 信号。

        应答不回显 type/idx, 由本方法记录请求上下文后随信号携带。
        越界固件回 NACK(NOT_FOUND)。"""
        self._fault_detail_pending = (int(ftype), int(idx))
        return self._send(JmCmd.FAULT_DETAIL, fault_diag.pack_detail_request(ftype, idx))

    def fault_clear(self, flags: int = fault_diag.CLEAR_FLAG_LATCHED):
        """清除故障(0xB0): {flags:u8}。bit0=清锁存故障(仅 IDLE), bit1=清历史记录。"""
        return self._send(JmCmd.CLEAR_FAULT, codec.wr_u8(flags & 0xFF))

    def motor_info_save(self, flags: int = 0):
        """固化motor_info(0xEA): {flags:u8}。默认(flags=0)仅写EEPROM;
        flags=MOTOR_INFO_SAVE_FLAG_FLASH 追加写Flash备份。"""
        return self._send(JmCmd.MOTOR_INFO_SAVE, codec.wr_u8(flags & 0xFF))

    def motor_info_reset(self, param_id: int = 0xFFFF):
        """电机配置恢复默认(0xEB): param_id=0xFFFF 全部恢复。"""
        return self._send(JmCmd.MOTOR_INFO_RESET, codec.wr_u16(param_id))

    def motor_info_recalib_reset(self):
        """清除标定状态以便重新标定(0xEC): 保留电机本体参数, 仅清 RAM, 需随后 motor_info_save() 固化。"""
        return self._send(JmCmd.MOTOR_INFO_RECALIB_RESET)

    def motor_info_erase(self):
        """固化清零(0xED): {magic:u32} 擦除 EEPROM 全部参数, RAM 同步恢复默认。
        魔数由固件校验, 防误触。"""
        return self._send(JmCmd.MOTOR_INFO_ERASE, codec.wr_u32(MAGIC_STORAGE_ERASE))

    # ---- PID 管理 0xA0~0xA6 ----
    def pid_autotune(self, ring_select: int, cur_bw_hz: float = 0.0,
                     vel_bw_hz: float = 0.0, pos_bw_hz: float = 0.0):
        """PID 理论估计(0xA0): 基于辨识参数零极点对消法计算三环PID。
        ring_select: 位掩码 bit0=电流环 bit1=速度环 bit2=位置环; bw<=0 使用固件默认。
        应答走 pid_autotune_result_received 信号, 仅 IDLE 态可执行。"""
        payload = struct.pack('<Bfff', ring_select & 0xFF, cur_bw_hz, vel_bw_hz, pos_bw_hz)
        return self._send(JmCmd.PID_AUTOTUNE, payload)

    def pid_source_set(self, ring_select: int, source: int):
        """PID 来源切换(0xA1): ring_select 0/1/2=电流/速度/位置, source 0=默认 1=Flash 2=理论 3=调试。"""
        payload = struct.pack('<BB', ring_select & 0xFF, source & 0xFF)
        return self._send(JmCmd.PID_SOURCE_SET, payload)

    def pid_source_get(self):
        """读取三环当前 PID 参数来源(0xA2), 应答走 pid_source_received 信号(3字节)。"""
        return self._send(JmCmd.PID_SOURCE_GET)

    def pid_param_set(self, ring: int, param_type: int, value: float):
        """实时写单个PID参数(0xA5): 仅 source=3(调试)时允许写, 允许运行时整定。
        ring: 0=D轴 1=Q轴 2=速度 3=位置; param_type: 1=kp 2=ki 3=kd 4=output_limit 5=integral_limit 6=output_filter_alpha"""
        payload = struct.pack('<BBf', ring & 0xFF, param_type & 0xFF, float(value))
        return self._send(JmCmd.PID_PARAM_SET, payload)

    def pid_param_get(self, ring: int, param_type: int):
        """实时读单个PID参数(0xA6), 应答走 pid_param_received 信号。"""
        payload = struct.pack('<BB', ring & 0xFF, param_type & 0xFF)
        return self._send(JmCmd.PID_PARAM_GET, payload)

    def pid_param_batch_set(self, ring: int, values: dict):
        """A5 原子批量写: values={param_type: float/int}。"""
        entries = bytearray([len(values) & 0xFF])
        for ptype, value in values.items():
            ptype = int(ptype)
            if ptype == 7:
                raw = struct.pack('<I', int(value) & 0xFFFFFFFF)
            else:
                raw = struct.pack('<f', float(value))
            entries.extend(bytes([ptype & 0xFF]))
            entries.extend(raw)
        return self._send(JmCmd.PID_PARAM_SET,
                          bytes([int(ring) & 0xFF, 0]) + bytes(entries))

    def trace_config(self, enable: bool, session_id: int = 0,
                     channel_mask: int = 0, rate_hz: int = 1000,
                     packet_samples: int = 4, flags: int = 0):
        """配置 TRACE(0xB9): enable + session:u16 + mask:u32 + rate:u32 + packet:u8 + flags:u8。"""
        payload = struct.pack('<BHII BB', 1 if enable else 0,
                              int(session_id) & 0xFFFF,
                              int(channel_mask) & 0xFFFFFFFF,
                              max(1, int(rate_hz)) & 0xFFFFFFFF,
                              max(1, min(8, int(packet_samples))),
                              int(flags) & 0xFF)
        return self._send(JmCmd.TRACE_CONFIG, payload)

    def trace_stop(self, session_id: int = 0):
        return self.trace_config(False, session_id=session_id)

    def sweep_start(self, test_mode: int, sweep_mode: int,
                    point_cfg: int, f_start_hz: float,
                    f_end_hz: float, amp: float,
                    bias: float = 0.0) -> bool:
        """发送 0x76 12B整数格式: 扫频幅值+直流偏置+格式标记。"""
        test_mode = int(test_mode)
        sweep_mode = int(sweep_mode)
        point_cfg = int(point_cfg)
        if not (0 <= test_mode <= 6 and 0 <= sweep_mode <= 2 and
                1 <= point_cfg <= 255):
            return False
        f_start_x10 = int(round(float(f_start_hz) * 10.0))
        f_end_x10 = int(round(float(f_end_hz) * 10.0))
        # 速度/位置参考类模式(3~5)量纲0.01, 力矩/电流类(0/1/2/6)量纲0.001
        amp_scale = 100.0 if test_mode in (3, 4, 5) else 1000.0
        amp_raw = int(round(float(amp) * amp_scale))
        bias_raw = int(round(float(bias) * amp_scale))
        if not (1 <= f_start_x10 <= f_end_x10 <= 65535 and
                1 <= amp_raw <= 65535 and -32768 <= bias_raw <= 32767):
            return False
        control = 0x80 | ((test_mode & 0x07) << 4) | ((sweep_mode & 0x03) << 2)
        payload = bytes([control, point_cfg & 0xFF])
        payload += codec.wr_u16(f_start_x10) + codec.wr_u16(f_end_x10)
        payload += codec.wr_u16(amp_raw) + codec.wr_i16(bias_raw)
        payload += codec.wr_u16(0xB076)
        return self._send(JmCmd.TEST_SWEEP_FREQ, payload)

    def sweep_stop(self) -> bool:
        """发送 0x76 短格式停止请求。"""
        return self._send(JmCmd.TEST_SWEEP_FREQ, b'\x00')

    # ---- 遥测订阅 / 遥控开关 ----
    def set_telemetry(self, enable: bool, mask: int, period_ms: int = 0):
        """遥控模式开关: enable=True 启动周期上报, False 停止。
        载荷 = enable(u8) + mask(u16) + period_ms(u16), 与固件 0xCB 解析一致。"""
        payload = struct.pack('<BHH', 1 if enable else 0, mask & 0xFFFF, period_ms & 0xFFFF)
        return self._send(JmCmd.SET_TELEMETRY, payload)

    # ---- CAN 管理 0xF0~0xF3 ----
    def cmd_set_can_id(self, new_id: int):
        """原子保存本机 CAN 节点地址(0xF0), 重启后过滤器使用新地址。"""
        if not 1 <= new_id <= 127:
            self.error_occurred.emit(f"CAN ID 越界: {new_id}, 应在 1~127 范围内")
            return False
        return self._send(JmCmd.SET_CAN_ID, struct.pack('<B', new_id & 0xFF))

    def begin_can_scan(self) -> bool:
        if self._tp.name != "can" or not self.is_open():
            return False
        self._tp.set_discovery_mode(True)
        return True

    def probe_can_node(self, node_id: int) -> bool:
        if self._tp.name != "can" or not self.is_open():
            return False
        return self._tp.send_to(node_id, JmCmd.READ_DEV_INFO)

    def discover_can_di(self, round_id: int, slot_exp: int,
                        slot_ms: int, nonce: int) -> bool:
        if self._tp.name != "can" or not self.is_open():
            return False
        payload = struct.pack('<BBBBI', 1, round_id & 0xFF,
                              slot_exp & 0xFF, slot_ms & 0xFF,
                              nonce & 0xFFFFFFFF)
        return self._tp.send_to(0, JmCmd.CAN_DI_DISCOVER, payload)

    def set_can_id_by_di(self, di56: bytes, new_id: int) -> bool:
        if self._tp.name != "can" or not self.is_open():
            return False
        if len(di56) != 7 or not 1 <= int(new_id) <= 127:
            return False
        return self._tp.send_to(
            0, JmCmd.CAN_DI_SET_ID, bytes(di56) + bytes([int(new_id)]))

    def identify_can_device(self, di56: bytes, duration_100ms: int = 30) -> bool:
        if self._tp.name != "can" or not self.is_open() or len(di56) != 7:
            return False
        duration = max(0, min(255, int(duration_100ms)))
        return self._tp.send_to(
            0, JmCmd.CAN_DI_IDENTIFY, bytes(di56) + bytes([duration]))

    def end_can_scan(self):
        if self._tp.name == "can":
            self._tp.set_discovery_mode(False)

    def select_can_node(self, node_id: int) -> bool:
        if self._tp.name != "can" or not self.is_open():
            return False
        if self._cyclic_cmd is not None or self._cyclic_pending is not None:
            self.stop_cyclic_mode(send_stop=True, reason='切换目标节点')
        selected = self._tp.set_motor_id(node_id)
        if selected:
            self._clear_position_zero_cache()
            self.position_config_received.emit(position.STATUS, 0, 0.0)
            self.can_node_selected.emit(int(node_id))
            self.query_position_config()
        return selected

    def cmd_switch_fd_mode(self, enable: bool) -> bool:
        """切换 CAN FD 运行期模式(0xF3): 仅 CAN 传输有效, UART 传输返回 False。
        enable=True 切换到 FD 长帧模式(单帧64B), False 切回经典模式(单帧8B)。
        切换为纯软件操作, 不重新初始化 FDCAN 外设。
        返回 True=上下位机均已切换成功, False=失败(硬件不支持或超时)。"""
        from transport.can_transport import CanTransport
        if not isinstance(self._tp, CanTransport):
            return False
        return self._tp.switch_fd_mode(enable)

    # ---------------- 帧分发(主线程槽) ----------------
    def _merge_and_emit_feedback(self, fb):
        """把部分字段帧合并到 _last_feedback, 再 emit 合并后的完整 fb。"""
        if 'pos' in getattr(fb, 'filled_fields', ()):
            self.position_sample_received.emit(float(fb.pos))
        merged = self._last_feedback
        filled = list(getattr(merged, 'filled_fields', ()))
        for field in getattr(fb, 'filled_fields', ()):
            try:
                value = getattr(fb, field)
                if value is None:
                    continue
                setattr(merged, field, value)
                if field not in filled:
                    filled.append(field)
            except Exception:
                pass
        merged.filled_fields = tuple(filled)
        # 浅拷贝后发射, 避免 QueuedConnection 槽拿到被持续修改的同一对象
        self.feedback_updated.emit(copy.copy(merged))

    def _on_frame(self, cmd: int, payload: bytes):
        self.raw_frame.emit(cmd, payload)

        # NACK
        if cmd == JmCmd.NACK:
            if len(payload) >= 2:
                if payload[0] == JmCmd.PROFILE_CONFIG and self._profile_pending is not None:
                    if payload[1] in (JmErr.UNSUPPORTED, JmErr.NOT_SUPPORTED):
                        self._profile_unsupported = True
                    self._profile_fail(f'0x5F 被拒绝，错误码 0x{payload[1]:02X}')
                elif payload[0] == JmCmd.PP:
                    self._profile_cache.pop(JmCmd.PP, None)
                    self._profile_revision = 0
                self.nack_received.emit(payload[0], payload[1])
            return

        if cmd == JmCmd.PROFILE_CONFIG:
            self._profile_reply(payload)
            return

        if cmd == JmCmd.POSITION_CONFIG:
            try:
                op, flags, value = position.parse_reply(payload)
            except ValueError:
                return
            if op != position.RESTORE:
                feedback = jp.FeedbackData()
                feedback.device_zero = value
                feedback.filled_fields = ('device_zero',)
                self._merge_and_emit_feedback(feedback)
            if op != position.STATUS:
                self.query_pos_vel()
                self.query_position_config()
            self.position_config_received.emit(op, flags, value)
            return

        # CALIB_QUERY(0x97) 详细状态应答: 8 字节 ACK, 不走通用 ACK 分支
        # (无论 state 为何都返回 ACK, 故需在 cmd<=SINGLE_STEP 通用 ACK 分支前特判)
        if cmd == JmCmd.CALIB_QUERY:
            self.calib_status_received.emit(jp.parse_calib_status(payload))
            return

        # PID_AUTOTUNE(0xA0) 应答: 8 字节 ACK(含 status/fail_reason), 不走通用 ACK 分支
        # (无论成功/失败都返回 8 字节 ACK, 故需在 cmd<=SINGLE_STEP 通用 ACK 分支前特判)
        if cmd == JmCmd.PID_AUTOTUNE:
            self.pid_autotune_result_received.emit(jp.parse_pid_autotune_ack(payload))
            return

        # PID_SOURCE_GET(0xA2) 应答: 3 字节 (cur_src/vel_src/pos_src), 不走通用 ACK 分支
        if cmd == JmCmd.PID_SOURCE_GET:
            if len(payload) >= 3:
                self.pid_source_received.emit(payload[0], payload[1], payload[2])
            return

        # SMOOTH_CFG_GET(0xA4) 应答: 整块 60B(param_id=0xFF) 或单字段 4B,
        # 首字节是数据而非 status, 必须在通用 ACK 分支(cmd<=SINGLE_STEP)之前特判
        if cmd == JmCmd.SMOOTH_CFG_GET:
            if len(payload) >= smoothstart.BLOCK_LEN:
                try:
                    cfg = smoothstart.unpack_block(payload[:smoothstart.BLOCK_LEN])
                    self.smooth_cfg_received.emit(smoothstart.PID_ALL, cfg)
                except ValueError as e:
                    self.error_occurred.emit(f"缓启配置整块解析失败: {e}")
            elif len(payload) >= 4:
                self.smooth_cfg_received.emit(0, payload[:4])  # 单字段: 无回显id, 由请求方跟踪
            return

        # PID_PARAM_GET(0xA6) 应答: 6 字节 (ring + param_type + 4B value), 不走通用 ACK 分支
        if cmd == JmCmd.PID_PARAM_GET:
            if len(payload) >= 6:
                self.pid_param_received.emit(payload[0], payload[1], payload[2:6])
            return

        # FAULT_SUMMARY(0xAA) 应答: 18B 摘要, 首字节是数据而非 status,
        # 必须在通用 ACK 分支(cmd<=SINGLE_STEP)之前特判
        if cmd == JmCmd.FAULT_SUMMARY:
            if len(payload) >= fault_diag.SUMMARY_LEN:
                try:
                    self.fault_summary_received.emit(
                        fault_diag.unpack_summary(payload[:fault_diag.SUMMARY_LEN]))
                except ValueError as e:
                    self.error_occurred.emit(f"故障摘要解析失败: {e}")
            return

        # FAULT_DETAIL(0xAB) 应答: 20B 详情记录, 应答不回显 type/idx,
        # 携带 fault_detail_get 发送时记录的请求上下文(与 0xA4 单字段"请求方跟踪"同思路)
        if cmd == JmCmd.FAULT_DETAIL:
            if len(payload) >= fault_diag.DETAIL_LEN:
                ftype, idx = self._fault_detail_pending if \
                    self._fault_detail_pending is not None else (-1, -1)
                self._fault_detail_pending = None
                try:
                    self.fault_detail_received.emit(
                        ftype, idx,
                        fault_diag.unpack_detail(payload[:fault_diag.DETAIL_LEN],
                                                 ftype, idx))
                except ValueError as e:
                    self.error_occurred.emit(f"故障详情解析失败: {e}")
            return

        # TEST_SWEEP_FREQ(0x76): 启动 ACK{session:u16,point_count:u16,duration_x100:u32};
        # 停止 ACK 为空。NACK 已在函数开头统一处理。
        if cmd == JmCmd.TEST_SWEEP_FREQ:
            if len(payload) == 8:
                self.bode_sweep_ack_received.emit({
                    'running': True,
                    'session_id': codec.rd_u16(payload, 0),
                    'point_count': codec.rd_u16(payload, 2),
                    'duration_x100': codec.rd_u32(payload, 4),
                })
                self.ack_received.emit(cmd)
            elif len(payload) == 0:
                self.bode_sweep_ack_received.emit({'running': False})
                self.ack_received.emit(cmd)
            return

        # TRACE_CONFIG 应答: session:u16 + actual_rate:u32 + packet:u8 + capacity:u16。
        if cmd == JmCmd.TRACE_CONFIG:
            if len(payload) == 9:
                self.trace_config_received.emit({
                    'session_id': codec.rd_u16(payload, 0),
                    'actual_rate_hz': codec.rd_u32(payload, 2),
                    'packet_samples': payload[6],
                    'buffer_capacity': codec.rd_u16(payload, 7),
                })
            elif len(payload) == 0:
                self.trace_config_received.emit({})
            return

        # ACK 类应答 (0x00~0xB8, payload[0]==status)
        if cmd <= JmCmd.SINGLE_STEP and len(payload) >= 1:
            if payload[0] == JmErr.OK:
                self.ack_received.emit(cmd)
            else:
                self.nack_received.emit(cmd, payload[0])
            return

        # READ_FEEDBACK(22B)
        if cmd == JmCmd.READ_FEEDBACK and len(payload) >= 22:
            self._merge_and_emit_feedback(jp.FeedbackData.from_feedback_payload(payload))
            return

        # READ_STATE
        if cmd == JmCmd.READ_STATE and len(payload) >= 4:
            self.state_updated.emit(*jp.parse_state(payload))
            return

        # READ_POS_VEL ~ READ_FAULT (0xC2~0xC8)
        if JmCmd.READ_PHASE_CURRENT <= cmd <= JmCmd.READ_FAULT:
            fb, filled = jp.parse_read_reply(cmd, payload)
            if fb is not None:
                self._merge_and_emit_feedback(fb)
            return


        # TRACE_DATA(0xBA): 主动批量波形帧，不进入普通反馈状态。
        if cmd == JmCmd.TRACE_DATA:
            if len(payload) < 25:
                return
            session = codec.rd_u16(payload, 0)
            sequence = codec.rd_u32(payload, 2)
            first_index = codec.rd_u32(payload, 6)
            rate = codec.rd_u32(payload, 10)
            mask = codec.rd_u32(payload, 14)
            count = payload[18]
            channels = payload[19]
            flags = payload[20]
            overflow = codec.rd_u32(payload, 21)
            if (rate == 0 or mask == 0 or (mask & ~0xFF) != 0 or
                    channels == 0 or channels != int(mask).bit_count()):
                return
            sweep_point = None
            phase_inc = None
            freq_mhz = None
            data_offset = 25
            if flags & 0x08:
                if len(payload) < 35:
                    return
                sweep_point = codec.rd_u16(payload, 25)
                phase_inc = codec.rd_u32(payload, 27)
                freq_mhz = codec.rd_u32(payload, 31)
                data_offset = 35
            expected = data_offset + count * channels * 4
            if count == 0 or expected != len(payload):
                return
            samples = []
            pos = data_offset
            for _ in range(count):
                row = [codec.rd_f32(payload, pos + i * 4)
                       for i in range(channels)]
                samples.append(row)
                pos += channels * 4
            self.trace_data_received.emit({
                'session_id': session, 'sequence': sequence,
                'first_sample_index': first_index, 'actual_rate_hz': rate,
                'channel_mask': mask, 'sample_count': count,
                'channels': channels, 'flags': flags,
                'overflow_count': overflow, 'samples': samples,
                'sweep_point': sweep_point, 'phase_inc': phase_inc,
                'f_actual_mhz': freq_mhz,
            })
            return

        # DEV_INFO: 28B 扩展格式 [21]proto_major [22]proto_minor(旧固件仅 20B)
        if cmd == JmCmd.READ_DEV_INFO and len(payload) >= 20:
            hw = codec.rd_u32(payload, 0)
            fw = codec.rd_u32(payload, 4)
            uid = bytes(payload[8:20])
            if len(payload) >= 23:
                self.fw_proto_version = (payload[21], payload[22])
            self.dev_info_received.emit(hw, fw, uid)
            return

        # DEV_NAME
        if cmd == JmCmd.READ_DEV_NAME:
            name = payload.rstrip(b'\x00').decode('utf-8', errors='replace')
            self.dev_name_received.emit(name)
            return

        # SET_CAN_ID: ACK{new_id:u8,restart_required:u8}; 兼容旧固件单字节 ACK。
        if cmd == JmCmd.SET_CAN_ID and len(payload) >= 1:
            self.can_id_set_result.emit(payload[0], bool(payload[1]) if len(payload) >= 2 else True)
            self.ack_received.emit(cmd)
            return

        # PARAM_READ 应答: param_id(u16) type(u8) value
        if cmd == JmCmd.PARAM_READ and len(payload) >= 3:
            param_id = codec.rd_u16(payload, 0)
            ptype = payload[2]
            value_bytes = payload[3:]
            self.param_read_result.emit(param_id, ptype, value_bytes)
            return

        # PARAM_WRITE 应答: param_id(u16) status(u8)
        if cmd == JmCmd.PARAM_WRITE and len(payload) >= 3:
            status = payload[2]
            if status == JmErr.OK:
                self.ack_received.emit(cmd)
            else:
                self.nack_received.emit(cmd, status)
            return

        # MOTOR_INFO_READ 应答(0xE6): param_id(u16) type(u8) value(4B)
        if cmd == JmCmd.MOTOR_INFO_READ and len(payload) >= 3:
            param_id = codec.rd_u16(payload, 0)
            ptype = payload[2]
            value_bytes = bytes(payload[3:7])  # 固定4字节
            self.motor_info_read_result.emit(param_id, ptype, value_bytes)
            return

        # MOTOR_INFO_WRITE 应答(0xE7): param_id(u16) status(u8)
        if cmd == JmCmd.MOTOR_INFO_WRITE and len(payload) >= 3:
            status = payload[2]
            if status == JmErr.OK:
                self.ack_received.emit(cmd)
            else:
                self.nack_received.emit(cmd, status)
            return

        # MOTOR_INFO_READ_BULK 应答(0xE8): start_id(u16) count(u8) value[count*4]
        if cmd == JmCmd.MOTOR_INFO_READ_BULK and len(payload) >= 3:
            start_id = codec.rd_u16(payload, 0)
            count = payload[2]
            values = []
            for i in range(count):
                off = 3 + i * 4
                if off + 4 > len(payload):
                    break
                values.append((start_id + i, bytes(payload[off:off + 4])))
            self.motor_info_read_bulk_result.emit(start_id, values)
            return

        # MOTOR_INFO_WRITE_BULK(0xE9) / MOTOR_INFO_SAVE(0xEA) / MOTOR_INFO_ERASE(0xED): ACK{status:u8}
        if cmd in (JmCmd.MOTOR_INFO_WRITE_BULK, JmCmd.MOTOR_INFO_SAVE,
                   JmCmd.MOTOR_INFO_ERASE) and len(payload) >= 1:
            status = payload[0]
            if status == JmErr.OK:
                self.ack_received.emit(cmd)
            else:
                self.nack_received.emit(cmd, status)
            return

        # TELEMETRY 同步遥测帧
        if cmd == JmCmd.TELEMETRY and len(payload) >= 2:
            fb, filled = jp.parse_telemetry(payload)
            if 'top_fsm' in filled:
                self.state_updated.emit(fb.top_fsm, fb.run_state, fb.ctrl_mode, fb.enable)
            self._merge_and_emit_feedback(fb)
            return

        # 其余: 作 ACK 处理
        if len(payload) >= 1:
            self.ack_received.emit(cmd)
        else:
            # 空 payload 帧: 既不匹配特化分支也不满足 ACK 条件, 上报避免队列死锁
            self.error_occurred.emit(f"空payload帧 cmd=0x{cmd:02X}")

    def _on_addressed_frame(self, node_id: int, cmd: int, payload: bytes):
        """解析扫描响应，同时保留产生响应的节点地址。"""
        if cmd == JmCmd.CAN_DI_DISCOVER and len(payload) == 8 and 1 <= node_id <= 127:
            self.can_di_discovered.emit(node_id, bytes(payload[:7]), payload[7])
            return
        if cmd == JmCmd.CAN_DI_SET_ID and len(payload) == 8 and 1 <= node_id <= 127:
            self.can_di_set_result.emit(node_id, bytes(payload[:7]), payload[7])
            return
        if cmd == JmCmd.CAN_DI_IDENTIFY and len(payload) == 8 and 1 <= node_id <= 127:
            self.can_di_identify_result.emit(node_id, bytes(payload[:7]), payload[7])
            return
        if cmd != JmCmd.READ_DEV_INFO or len(payload) < 20 or not 1 <= node_id <= 127:
            return
        hw = codec.rd_u32(payload, 0)
        fw = codec.rd_u32(payload, 4)
        uid = bytes(payload[8:20])
        reported_id = payload[20] if len(payload) >= 21 else node_id
        if len(payload) >= 23:
            self.fw_proto_version = (payload[21], payload[22])
        self.can_node_discovered.emit(node_id, hw, fw, uid, reported_id)
