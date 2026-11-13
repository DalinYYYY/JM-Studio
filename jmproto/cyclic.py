"""CAN cyclic/PVT payloads. Output shaft rad, rad/s and Nm; little endian."""
import math
import struct

from .cmd_def import JmCmd

CYCLIC_CMDS = (JmCmd.ETHERCAT_CSP, JmCmd.ETHERCAT_CSV, JmCmd.ETHERCAT_CST)
PVT_START, PVT_END = 1, 2
MAX_PERIOD_MS = 10.0  # watchdog is 20 ms; leave time for one delayed cycle


def number(values, name):
    try:
        value = float(values.get(name, 0))
    except (ValueError, TypeError) as exc:
        raise ValueError(f'{name} 必须是有限数') from exc
    if not math.isfinite(value) or abs(value) > 3.402823466e38:
        raise ValueError(f'{name} 超出 float32 有限范围')
    return value


def pack_setpoint(cmd, values):
    cmd = JmCmd(cmd)
    if cmd not in CYCLIC_CMDS:
        raise ValueError('仅 CSP/CSV/CST 支持周期发送')
    key, extra = {JmCmd.ETHERCAT_CSP: ('pos', 'vel_ff'),
                  JmCmd.ETHERCAT_CSV: ('vel', 'acc'),
                  JmCmd.ETHERCAT_CST: ('torque', 'slope')}[cmd]
    value = number(values, key)
    if extra not in values:
        return struct.pack('<f', value)
    limit = number(values, extra)
    if cmd != JmCmd.ETHERCAT_CSP and limit <= 0:
        raise ValueError(f'{extra} 必须大于 0')
    return struct.pack('<ff', value, limit)


def validate_period(period_ms):
    period = float(period_ms)
    if not math.isfinite(period) or not 0.5 <= period <= MAX_PERIOD_MS:
        raise ValueError('发送周期必须为 0.5~10 ms（固件断流保护为 20 ms）')
    return period


def pack_pvt_point(values):
    pos, vel = number(values, 'pos'), number(values, 'vel')
    dt, seq, flags = (number(values, name) for name in ('dt_ms', 'seq', 'flags'))
    if any(v != int(v) for v in (dt, seq, flags)):
        raise ValueError('PVT 时间、序号和标志必须是整数')
    if not 0 <= dt <= 65535 or not 0 <= seq <= 255 or int(flags) & ~3:
        raise ValueError('PVT 时间、序号或标志越界')
    dt, seq, flags = int(dt), int(seq), int(flags)
    if flags & PVT_START:
        if flags != PVT_START or seq != 0 or dt != 0 or vel != 0:
            raise ValueError('PVT 首点须为 seq=0、dt_ms=0、vel=0、flags=1')
    elif dt < 1:
        raise ValueError('PVT 段时长必须为 1~65535 ms')
    if flags & PVT_END and vel != 0:
        raise ValueError('PVT 终点速度必须为 0')
    return struct.pack('<ffHBB', pos, vel, int(dt), int(seq), int(flags))
