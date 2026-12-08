"""
关节电机命令码 / 错误码 / 遥测位掩码定义

忠实转写固件 User/Protocol/joint_proto/jm_cmd_def.h。
CMD 0x00~0xB8 段数值与 state_define.h 的 ctrl_mode_e 一致。
"""

from enum import IntEnum


class SweepTestMode(IntEnum):
    TORQUE_TO_VELOCITY = 0
    CURRENT_TO_VELOCITY = 1
    CURRENT_TO_CURRENT = 2
    VELOCITY_TO_POSITION = 3
    VELOCITY_TO_VELOCITY = 4
    POSITION_TO_POSITION = 5
    CURRENT_MEAS_TO_VELOCITY = 6


class SweepMode(IntEnum):
    LINEAR = 0
    LOG = 1
    STEP = 2  # 1Hz固定步进, 频点数由起止频率决定


# 0xEA MOTOR_INFO_SAVE 载荷 flags 位定义(与固件 jm_cmd_def.h 一致):
# 默认(flags=0)仅写 EEPROM(上电优先加载); FLASH 位=1 追加写 Flash 备份。
MOTOR_INFO_SAVE_FLAG_FLASH = 1 << 0


class JmCmd(IntEnum):
    """关节电机命令码"""
    # 系统控制 0x00~0x0F
    IDLE = 0x00
    HOLD = 0x01
    BRAKE = 0x02
    ESTOP = 0x03
    ENABLE = 0x04
    DISABLE = 0x05
    STOP = 0x06
    SOFT_RESET = 0x07  # 软件复位: {magic:u32} ACK后延迟约200ms复位
    POSITION_CONFIG = 0x08  # 关节零位/坐标管理，独立配置命令

    # 运动控制 0x10~0x2F
    OPEN_LOOP = 0x10
    CURRENT = 0x11
    TORQUE = 0x12
    MIT = 0x13
    VELOCITY = 0x14
    POSITION = 0x15
    POSITION_VELOCITY = 0x16
    POSITION_TORQUE = 0x17
    VELOCITY_TORQUE = 0x18
    DUTY_CYCLE = 0x19
    VOLTAGE_VECTOR = 0x1A
    FIELD_WEAKENING = 0x1B
    SENSORLESS = 0x1C

    # 高级力控 0x30~0x4F
    IMPEDANCE = 0x30
    ADMITTANCE = 0x31
    FORCE_CONTROL = 0x32
    FORCE_POSITION_HYBRID = 0x33
    GRAVITY_COMPENSATION = 0x34
    COLLISION_DETECTION = 0x35
    ZERO_FORCE = 0x36
    CONSTANT_FORCE = 0x37
    VARIABLE_IMPEDANCE = 0x38
    ADAPTIVE_GRAVITY_COMP = 0x39
    LANDING_BUFFER = 0x3A

    # 轨迹同步 0x50~0x6F
    PVT = 0x50
    CUBIC_SPLINE = 0x51
    TRAPEZOIDAL_TRAJ = 0x52
    S_CURVE_TRAJ = 0x53
    HOMING = 0x54
    CANOPEN_SYNC = 0x55
    ETHERCAT_CSP = 0x56
    ETHERCAT_CSV = 0x57
    ETHERCAT_CST = 0x58
    PP = 0x59
    PV = 0x5A
    PT = 0x5B
    ELECTRONIC_GEAR = 0x5C
    ELECTRONIC_CAM = 0x5D
    PROFILE_CONFIG = 0x5F

    # 负载模拟 0x60~0x6F (0x68~0x6F 预留扩展)
    # 码值顺序即实施顺序: 0x60 第一版 → 0x61~0x64 第二版 → 0x65~0x67 按需
    PASSIVE_TORQUE = 0x60   # 被动恒转矩: t_set(f32) 方向跟随转速
    DYNAMIC_TORQUE = 0x61   # 动态转矩: 阶跃/正弦/方波/单脉冲
    QUADRATIC_LOAD = 0x62   # 平方转矩负载(风机/水泵): k(f32)
    CONSTANT_POWER = 0x63   # 恒功率负载(主轴/卷绕): p(f32)
    FRICTION_LOAD = 0x64    # 摩擦负载(库仑+粘性): t_c,b(f32×2)
    INERTIA_SIM = 0x65      # 惯量模拟: j_sim,t_bias(f32×2)
    DUTY_PROFILE = 0x66     # 工况谱复现: 下载/启动/停止/清空
    IMPACT_LOAD = 0x67      # 冲击/过载: 分层限幅+冷却期

    # 特殊应用与测试 0x70~0x7F
    STEP_DIR = 0x70
    ANALOG_INPUT = 0x71
    PWM_INPUT = 0x72
    JOG = 0x73
    SAFE_TEACH = 0x74
    TEST_AGING = 0x75
    TEST_SWEEP_FREQ = 0x76
    TEST_COGGING = 0x77
    TEST_FRICTION = 0x78
    TEST_INERTIA = 0x79
    TEST_CURRENT_LOOP = 0x7A
    TEST_VELOCITY_LOOP = 0x7B

    # 多电机同步触发预留 0x80~0x8F (仅定义命令码, 不实现, 回 NACK(NOT_SUPPORTED))
    #   0x80 SYNC: CANopen-style 周期同步帧
    #   0x81 PRESET_AND_TRIGGER: 预存指令不执行
    #   0x82 TRIGGER: 广播触发同步执行
    SYNC = 0x80                # 预留: 周期同步帧
    PRESET_AND_TRIGGER = 0x81  # 预留: 预存指令不执行
    TRIGGER = 0x82             # 预留: 广播触发同步执行

    # 校准 0x90~0xAF: 类别命令+子命令模式
    # 0x90-0x96: payload[0]=子模式ID, 进入CALIB态并启动标定
    # 0x97: 进度查询, 返回 8 字节详细状态 ACK (state/fail_reason/progress/level/submode/step/step_total/reserved)
    # 0x98: 中止标定, ACK
    CALIB_LEVEL1 = 0x90  # L1 驱动硬件底层
    CALIB_LEVEL2 = 0x91  # L2 电机电气身份
    CALIB_LEVEL3 = 0x92  # L3 编码器校准
    CALIB_LEVEL4 = 0x93  # L4 转矩基础
    CALIB_LEVEL5 = 0x94  # L5 非线性补偿
    CALIB_LEVEL6 = 0x95  # L6 负载系统级
    CALIB_LEVEL7 = 0x96  # L7 自动化集成
    CALIB_QUERY = 0x97   # 进度查询
    CALIB_ABORT = 0x98   # 中止标定

    # PID 管理 0xA0~0xAF: 三环独立参数来源管理 + 实时调试
    # 0xA0: 触发理论估计(零极点对消法)并自动设 source=2, ring_mask位掩码(bit0=电流环 bit1=速度环 bit2=位置环), 仅IDLE态
    # 0xA1: 独立切换某环 source(0=默认 1=Flash 2=理论估计 3=调试), 仅IDLE态
    # 0xA2: 读取三环当前 source 状态
    # 0xA3: 缓启动渐变配置逐字段写(RAM立即生效+镜像motor_info, 需0xEA固化)
    # 0xA4: 缓启动渐变配置读(单字段4B / param_id=0xFF整块60B多帧)
    # 0xA5: 实时写单个PID参数(调试模式, 直接写profile, ISR下一拍生效)
    # 0xA6: 实时读单个PID参数
    PID_AUTOTUNE = 0xA0    # PID 理论估计
    PID_SOURCE_SET = 0xA1  # PID 来源切换
    PID_SOURCE_GET = 0xA2  # 读 PID 来源状态
    SMOOTH_CFG_SET = 0xA3  # 缓启配置写
    SMOOTH_CFG_GET = 0xA4  # 缓启配置读
    PID_PARAM_SET = 0xA5   # 实时写PID参数
    PID_PARAM_GET = 0xA6   # 实时读PID参数

    # 故障管理 0xAA~0xAB: fault_mgr 分级故障管理(协议 v1.9)
    # 0xAA: 故障摘要读(无载荷, 应答18B 掩码/级别活动/最高优先级/降功率)
    # 0xAB: 故障详情读(type(0=活动优先级序/1=历史时间倒序)+idx, 应答20B 记录)
    # 0xAC: 故障事件主动上报(M->H 无应答, 预留二期, 回 NACK(NOT_SUPPORTED))
    FAULT_SUMMARY = 0xAA   # 故障摘要读
    FAULT_DETAIL = 0xAB    # 故障详情读
    FAULT_EVENT = 0xAC     # 故障事件主动上报(预留, 不实现)

    # 系统诊断 0xB0~0xBF
    CLEAR_FAULT = 0xB0
    DIAGNOSTIC = 0xB1
    ENTER_BOOTLOADER = 0xB2
    SAVE_CONFIG = 0xB3
    FACTORY_RESET = 0xB4
    START_LOG = 0xB5
    STOP_LOG = 0xB6
    HIGH_SPEED_DAQ = 0xB7
    SINGLE_STEP = 0xB8
    TRACE_CONFIG = 0xB9
    TRACE_DATA = 0xBA

    # 反馈查询 0xC0~0xCF
    READ_FEEDBACK = 0xC0
    READ_STATE = 0xC1
    READ_PHASE_CURRENT = 0xC2
    READ_DQ_CURRENT = 0xC3
    READ_BUS = 0xC4
    READ_TEMPERATURE = 0xC5
    READ_POS_VEL = 0xC6
    READ_MULTITURN = 0xC7
    READ_FAULT = 0xC8
    READ_DEBUG = 0xC9
    TELEMETRY = 0xCA
    SET_TELEMETRY = 0xCB
    # OTA 预留 0xCC~0xCF (仅定义命令码, 不实现, 回 NACK(NOT_SUPPORTED))
    OTA_START = 0xCC   # 预留: 固件升级启动
    OTA_DATA = 0xCD    # 预留: 固件数据分块
    OTA_END = 0xCE     # 预留: 固件升级结束
    OTA_RESUME = 0xCF  # 预留: 断点续传查询

    # 设备信息 0xD0~0xDF
    READ_DEV_INFO = 0xD0
    READ_DEV_NAME = 0xD1
    HEARTBEAT = 0xD2

    # 参数读写 0xE0~0xEF
    PARAM_READ = 0xE0
    PARAM_WRITE = 0xE1
    PARAM_READ_BULK = 0xE2
    PARAM_WRITE_BULK = 0xE3
    PARAM_SAVE = 0xE4
    PARAM_RESET = 0xE5
    # 电机配置(motor_info)读写 0xE6~0xEB: 独立于0xE0-0xE5的运行时参数,
    # 面向Flash/EEPROM持久化的硬件配置/校准数据。固定4字节值传输。
    MOTOR_INFO_READ = 0xE6        # 读单个电机配置
    MOTOR_INFO_WRITE = 0xE7       # 写单个电机配置(RAM, 需0xEA固化)
    MOTOR_INFO_READ_BULK = 0xE8   # 批量读(块内连续ID, 固定4B/值)
    MOTOR_INFO_WRITE_BULK = 0xE9  # 批量写(块内连续ID, 固定4B/值)
    MOTOR_INFO_SAVE = 0xEA        # 固化motor_info: {flags:u8可选}, bit0=1追加写Flash备份(默认仅EEPROM)
    MOTOR_INFO_RESET = 0xEB       # 恢复默认(param_id=0xFFFF全部)
    MOTOR_INFO_RECALIB_RESET = 0xEC  # 清除标定状态以便重新标定(保留电机本体参数)
    MOTOR_INFO_ERASE = 0xED       # 固化清零: {magic:u32} 擦除EEPROM全部参数(RAM同回默认)

    # CAN管理与通用 0xF0~0xFF
    SET_CAN_ID = 0xF0
    SET_BAUDRATE = 0xF1
    BROADCAST_SYNC = 0xF2
    SET_FD_MODE = 0xF3
    CAN_DI_DISCOVER = 0xF4
    CAN_DI_SET_ID = 0xF5
    CAN_DI_IDENTIFY = 0xF6
    NACK = 0xFE


class JmErr(IntEnum):
    """错误码(NACK 0xFE 的 err_code)。
    0x01 UNSUPPORTED: 命令码不识别; 0x13 NOT_SUPPORTED: 命令码已定义但未实现(预留命令)。"""
    OK = 0x00
    UNSUPPORTED = 0x01
    OUT_OF_RANGE = 0x02
    STATE_DENY = 0x03
    BAD_PARAM_ID = 0x04
    CRC = 0x05
    LENGTH = 0x06
    READ_ONLY = 0x07
    FLASH = 0x08
    FAULT_STATE = 0x09
    CALIB_BUSY = 0x0A
    # 新增 0x0B~0x0F
    PENDING = 0x0B         # 异步已排队(即时 NACK 携带 seq)
    BUSY = 0x0C            # 忙(双通道主控被占用)
    UNAUTHORIZED = 0x0D    # 鉴权失败(令牌不匹配)
    RATE_LIMIT = 0x0E      # 速率限制(命令频率超限)
    NOT_FOUND = 0x0F       # 未找到(资源/文件/记录不存在)
    # 新增 0x10~0x12 (Flash 详细错误码)
    FLASH_ERASE = 0x10     # Flash 擦除失败
    FLASH_WRITE = 0x11     # Flash 写入失败
    FLASH_VERIFY = 0x12    # Flash 校验失败(读回不匹配)
    # 新增 0x13 (预留命令专用)
    NOT_SUPPORTED = 0x13   # 命令码已定义但当前固件未实现(预留命令如 OTA/SYNC)
    # 新增 0x14~0x16 (存储详细错误码, 与固件 jm_cmd_def.h 一致)
    SAVE_LIMIT = 0x14      # 固化次数超限(寿命保护)
    EEPROM_WRITE = 0x15    # EEPROM 写入失败
    EEPROM_VERIFY = 0x16   # EEPROM 回读校验失败
    STORAGE_NOT_INIT = 0x17  # 存储服务未初始化(Flash 设备 init 失败/未执行)


class CalibState(IntEnum):
    """标定子状态, 与固件 calib_types.h:calib_state_e 一致 (0x97 ACK 字段 0)"""
    IDLE = 0      # 空闲(未开始或已完成)
    RUNNING = 1   # 标定进行中
    DONE = 2      # 标定完成(成功)
    FAILED = 3    # 标定失败


class CalibFailReason(IntEnum):
    """标定失败原因码, 与固件 calib_types.h:calib_fail_reason_e 一致 (0x97 ACK 字段 1)"""
    NONE = 0             # 无失败
    TIMEOUT = 1          # 超时(电机卡转/无响应)
    OUT_OF_RANGE = 2     # 结果超物理范围(负值/零值/过大)
    DEP_NOT_MET = 3      # 前置标定未完成
    SAMPLE_ABNORMAL = 4  # 采样异常(NaN/方差过大)
    MOTOR_STUCK = 5      # 电机未转动
    OVER_CURRENT = 6     # 过流
    OVER_SPEED = 7       # 超速
    FLASH_WRITE = 8      # 持久化失败
    ABORTED = 9          # 被中止


# 标定状态中文名 (供 UI 显示)
CALIB_STATE_CN = {
    CalibState.IDLE: "空闲",
    CalibState.RUNNING: "进行中",
    CalibState.DONE: "完成",
    CalibState.FAILED: "失败",
}


# 失败原因中文名 (供 UI 显示)
CALIB_FAIL_REASON_CN = {
    CalibFailReason.NONE: "无",
    CalibFailReason.TIMEOUT: "超时",
    CalibFailReason.OUT_OF_RANGE: "结果越界",
    CalibFailReason.DEP_NOT_MET: "前置未完成",
    CalibFailReason.SAMPLE_ABNORMAL: "采样异常",
    CalibFailReason.MOTOR_STUCK: "电机未转",
    CalibFailReason.OVER_CURRENT: "过流",
    CalibFailReason.OVER_SPEED: "超速",
    CalibFailReason.FLASH_WRITE: "Flash写入失败",
    CalibFailReason.ABORTED: "被中止",
}


class CalibDetail(IntEnum):
    """0x97 第 8 字节的辅助细节码；旧固件 reserved=0 仍兼容。"""
    NONE = 0
    FLUX_SPEED_UNSTABLE = 1
    FLUX_SPEED_LOW = 2
    FLUX_NONFINITE = 3
    FLUX_VOLTAGE_INVALID = 4
    FLUX_EMF_NONPOSITIVE = 5
    FLUX_VARIANCE_HIGH = 6
    FLUX_D_AXIS_MISMATCH = 7
    FLUX_PARAM_INVALID = 8
    FLUX_POLE_PAIRS_MISMATCH = 9
    FLUX_RESULT_INVALID = 10
    FLUX_SUBMIT_FAILED = 11
    FLUX_NOT_STABLE = 12
    FLUX_DRIVE_LIMIT = 13
    COG_PARAM_INVALID = 14
    COG_BIN_MISSING = 15
    COG_POINT_TIMEOUT = 16
    COG_DRIVE_LIMIT = 17
    COG_NOT_STABLE = 18
    COG_ENCODER_JUMP = 19
    COG_SPEED_LIMIT = 20
    ENCODER_SAMPLE = 21
    ENCODER_TRAVEL = 22
    ENCODER_PHASE_MISMATCH = 23


CALIB_DETAIL_CN = {
    CalibDetail.NONE: "",
    CalibDetail.FLUX_SPEED_UNSTABLE: "采样时转速超出稳定范围",
    CalibDetail.FLUX_SPEED_LOW: "转速过低或反向",
    CalibDetail.FLUX_NONFINITE: "电流/转速/计算值非有限",
    CalibDetail.FLUX_VOLTAGE_INVALID: "母线/PWM电压重建无效",
    CalibDetail.FLUX_EMF_NONPOSITIVE: "反电势/瞬时磁链非正",
    CalibDetail.FLUX_VARIANCE_HIGH: "磁链样本方差过大",
    CalibDetail.FLUX_D_AXIS_MISMATCH: "d轴反电势残差过大",
    CalibDetail.FLUX_PARAM_INVALID: "磁链辨识输入参数无效",
    CalibDetail.FLUX_POLE_PAIRS_MISMATCH: "配置与运行期极对数不一致",
    CalibDetail.FLUX_RESULT_INVALID: "磁链结果无效或越界",
    CalibDetail.FLUX_SUBMIT_FAILED: "磁链结果提交失败",
    CalibDetail.FLUX_NOT_STABLE: "未形成完整稳定采样窗口",
    CalibDetail.FLUX_DRIVE_LIMIT: "限流/限压下无法达到目标转速",
    CalibDetail.COG_PARAM_INVALID: "齿槽标定所需电机参数或三环参数无效",
    CalibDetail.COG_BIN_MISSING: "齿槽正反采样未覆盖全部角度",
    CalibDetail.COG_POINT_TIMEOUT: "齿槽静态点未达到位置和速度稳定条件",
    CalibDetail.COG_DRIVE_LIMIT: "齿槽标定持续限流，驱动能力不足",
    CalibDetail.COG_NOT_STABLE: "齿槽标定起步、换向或减速未稳定",
    CalibDetail.COG_ENCODER_JUMP: "齿槽标定编码器角度持续跳变",
    CalibDetail.COG_SPEED_LIMIT: "齿槽标定PLL机械速度连续超限10ms",
    CalibDetail.ENCODER_SAMPLE: "原始编码器角无效或对齐后仍在移动",
    CalibDetail.ENCODER_TRAVEL: "正反机械位移不足、不对称或回程未闭合",
    CalibDetail.ENCODER_PHASE_MISMATCH: "编码器方向与本轮相序辨识相反",
}


def calib_detail_name(detail: int) -> str:
    try:
        return CALIB_DETAIL_CN[CalibDetail(detail)]
    except (ValueError, KeyError):
        return f"未知细节(0x{detail:02X})"


class PidAutotuneFailReason(IntEnum):
    """PID 理论估计失败原因码, 与固件 jm_proto_ops.c:app_pid_autotune 一致 (0x9A ACK 字段 1)"""
    NONE = 0              # 无失败
    CALIB_NOT_READY = 1   # 辨识数据未就绪(R/L 为默认值或未标定)
    NOT_IDLE = 2          # 非 IDLE 态
    BAD_PARAM = 3         # 参数无效(ring_mask 越界 / 带宽非法)


# PID 理论估计失败原因中文名 (供 UI 显示)
PID_AUTOTUNE_FAIL_REASON_CN = {
    PidAutotuneFailReason.NONE: "无",
    PidAutotuneFailReason.CALIB_NOT_READY: "辨识未就绪",
    PidAutotuneFailReason.NOT_IDLE: "非IDLE态",
    PidAutotuneFailReason.BAD_PARAM: "参数无效",
}


def pid_autotune_fail_reason_name(reason: int) -> str:
    """返回 PID 理论估计失败原因中文名, 未知则返回 (数值)"""
    try:
        return PID_AUTOTUNE_FAIL_REASON_CN[PidAutotuneFailReason(reason)]
    except (ValueError, KeyError):
        return f"({reason})"


# 标定级别中文名 (1-7)
CALIB_LEVEL_CN = {
    1: "L1 驱动硬件",
    2: "L2 电机电气",
    3: "L3 编码器",
    4: "L4 转矩基础",
    5: "L5 非线性补偿",
    6: "L6 负载系统",
    7: "L7 自动化集成",
}


# 标定子模式中文名: CALIB_SUBMODE_CN[level][submode]
CALIB_SUBMODE_CN = {
    1: {1: "ADC偏置", 2: "ADC增益", 3: "电流传感器", 4: "温度传感器", 5: "母线电压", 6: "死区特性"},
    2: {1: "相序识别", 2: "极对数", 3: "R相电阻", 4: "Ld电感", 5: "Lq电感", 6: "磁链"},
    3: {1: "零位", 2: "方向校验", 3: "线性度", 4: "正余弦/旋变", 5: "多圈零点"},
    4: {1: "力矩常数Kt"},
    5: {1: "齿槽补偿", 2: "摩擦补偿", 3: "死区补偿", 4: "磁饱和"},
    6: {1: "负载惯量", 2: "负载阻尼", 3: "回程间隙", 4: "PID自整定"},
    7: {1: "一键全自动"},
}


def calib_state_name(state: int) -> str:
    """返回标定状态中文名, 未知则返回 (数值)"""
    try:
        return CALIB_STATE_CN[CalibState(state)]
    except (ValueError, KeyError):
        return f"({state})"


def calib_fail_reason_name(reason: int) -> str:
    """返回失败原因中文名, 未知则返回 (数值)"""
    try:
        return CALIB_FAIL_REASON_CN[CalibFailReason(reason)]
    except (ValueError, KeyError):
        return f"({reason})"


def calib_level_submode_name(level: int, submode: int) -> str:
    """返回 "级别/子模式" 中文描述, 未知则降级为 L{level}.{submode}"""
    lvl_cn = CALIB_LEVEL_CN.get(int(level), f"L{level}")
    sub_cn = CALIB_SUBMODE_CN.get(int(level), {}).get(int(submode), f".{submode}")
    return f"{lvl_cn} / {sub_cn}"


class JmTlmBit:
    """同步遥测分组位掩码(0xCA/0xCB 共用), 与固件 jm_telemetry_bit_e 一致"""
    POS_VEL = (1 << 0)
    DQ = (1 << 1)
    PHASE = (1 << 2)
    BUS = (1 << 3)
    TEMP = (1 << 4)
    MULTITURN = (1 << 5)
    TORQUE = (1 << 6)
    FAULT = (1 << 7)
    STATE = (1 << 8)
    DEBUG = (1 << 9)  # 变长组，帧内始终放在固定长度组之后
    CURRENT_TARGET = (1 << 10)
    MOTION_TARGET = (1 << 11)
    CYCLIC = (1 << 12)

    # (mask位, 中文标签) 列表, 供 UI 生成勾选框
    ITEMS = [
        (POS_VEL, "位置/速度"),
        (DQ, "DQ电流"),
        (PHASE, "三相电流"),
        (BUS, "母线"),
        (TEMP, "温度"),
        (MULTITURN, "多圈"),
        (TORQUE, "力矩"),
        (FAULT, "故障/警告"),
        (STATE, "状态机"),
        (DEBUG, "调试通道"),
        (CURRENT_TARGET, "电流目标(ID/IQ)"),
        (MOTION_TARGET, "速度/位置目标"),
        (CYCLIC, "周期模式统计"),
    ]


class JmParamType(IntEnum):
    """参数类型码(0xE0 读应答的 type 字段)"""
    U8 = 0
    I8 = 1
    U16 = 2
    I16 = 3
    U32 = 4
    I32 = 5
    F32 = 6
    STR = 7


class TopFsm(IntEnum):
    """系统顶层主状态, 与固件 state_define.h:top_fsm_e 严格一致(数值即上报 top_fsm)"""
    INIT = 0        # 系统初始化
    SAFETY = 1      # 安全/急停(最高优先级, 任意态可进入)
    FAULT = 2       # 故障(任意态可进入)
    IDLE = 3        # 待机(伺服失能)
    READY = 4       # 就绪(已使能, 等待运行指令, 电机不动)
    RUN = 5         # 运行(运行子状态生效)
    CALIB = 6       # 校准
    CONFIG = 7      # 配置
    BOOTLOADER = 8  # 固件升级


# 顶层状态中文名(供 UI 显示)
TOP_FSM_CN = {
    TopFsm.INIT: "初始化",
    TopFsm.SAFETY: "急停/安全",
    TopFsm.FAULT: "故障",
    TopFsm.IDLE: "待机",
    TopFsm.READY: "就绪",
    TopFsm.RUN: "运行",
    TopFsm.CALIB: "校准",
    TopFsm.CONFIG: "配置",
    TopFsm.BOOTLOADER: "升级",
}


class RunState(IntEnum):
    """电机运行子状态, 与固件 state_define.h:run_state_e 严格一致(数值即上报 run_state)"""
    IDLE = 0
    HOLD = 1
    OPEN_LOOP = 2
    CURRENT = 3
    TORQUE = 4
    MIT = 5
    VELOCITY = 6
    POSITION = 7
    POSITION_VELOCITY = 8
    POSITION_TORQUE = 9
    VELOCITY_TORQUE = 10
    PROFILE_VELOCITY = 11
    PROFILE_TORQUE = 12
    DUTY_CYCLE = 13
    VOLTAGE_VECTOR = 14
    FIELD_WEAKENING = 15
    SENSORLESS = 16
    IMPEDANCE = 17
    ADMITTANCE = 18
    FORCE_CONTROL = 19
    FORCE_POSITION_HYBRID = 20
    GRAVITY_COMPENSATION = 21
    COLLISION_DETECTION = 22
    ZERO_FORCE = 23
    CONSTANT_FORCE = 24
    VARIABLE_IMPEDANCE = 25
    ADAPTIVE_GRAVITY_COMP = 26
    LANDING_BUFFER = 27
    PVT = 28
    CUBIC_SPLINE = 29
    TRAPEZOIDAL_TRAJ = 30
    S_CURVE_TRAJ = 31
    HOMING = 32
    ELECTRONIC_GEAR = 33
    ELECTRONIC_CAM = 34
    PASSIVE_TORQUE = 35
    DYNAMIC_TORQUE = 36
    QUADRATIC_LOAD = 37
    CONSTANT_POWER = 38
    FRICTION_LOAD = 39
    INERTIA_SIM = 40
    DUTY_PROFILE = 41
    IMPACT_LOAD = 42
    STEP_DIR = 43
    ANALOG_INPUT = 44
    PWM_INPUT = 45
    JOG = 46
    SAFE_TEACH = 47
    TEST_AGING = 48
    TEST_SWEEP_FREQ = 49
    TEST_COGGING = 50
    TEST_FRICTION = 51
    TEST_INERTIA = 52
    DIAGNOSTIC = 53
    HIGH_SPEED_DAQ = 54
    SINGLE_STEP = 55
    PROFILE_POSITION = 56
    CYCLIC_POSITION = 57
    CYCLIC_VELOCITY = 58
    CYCLIC_TORQUE = 59


# 运行子状态中文名(供 UI 显示)
RUN_STATE_CN = {
    RunState.CYCLIC_POSITION: "周期位置 CSP",
    RunState.CYCLIC_VELOCITY: "周期速度 CSV",
    RunState.CYCLIC_TORQUE: "周期力矩 CST",
    RunState.IDLE: "空闲",
    RunState.HOLD: "位置保持",
    RunState.OPEN_LOOP: "开环",
    RunState.CURRENT: "电流环",
    RunState.TORQUE: "力矩环",
    RunState.MIT: "MIT",
    RunState.VELOCITY: "速度环",
    RunState.POSITION: "位置环",
    RunState.POSITION_VELOCITY: "位置+速度",
    RunState.POSITION_TORQUE: "位置+力矩",
    RunState.VELOCITY_TORQUE: "速度+力矩",
    RunState.PROFILE_VELOCITY: "轮廓速度",
    RunState.PROFILE_TORQUE: "轮廓力矩",
    RunState.DUTY_CYCLE: "占空比",
    RunState.VOLTAGE_VECTOR: "电压矢量",
    RunState.FIELD_WEAKENING: "弱磁",
    RunState.SENSORLESS: "无感FOC",
    RunState.IMPEDANCE: "阻抗",
    RunState.ADMITTANCE: "导纳",
    RunState.FORCE_CONTROL: "力控",
    RunState.FORCE_POSITION_HYBRID: "力位混合",
    RunState.GRAVITY_COMPENSATION: "重力补偿",
    RunState.COLLISION_DETECTION: "碰撞检测",
    RunState.ZERO_FORCE: "零力",
    RunState.CONSTANT_FORCE: "恒力",
    RunState.VARIABLE_IMPEDANCE: "变阻抗",
    RunState.ADAPTIVE_GRAVITY_COMP: "自适应重力补偿",
    RunState.LANDING_BUFFER: "落地缓冲",
    RunState.PVT: "PVT",
    RunState.CUBIC_SPLINE: "三次样条",
    RunState.TRAPEZOIDAL_TRAJ: "梯形轨迹",
    RunState.S_CURVE_TRAJ: "S曲线",
    RunState.HOMING: "回零",
    RunState.ELECTRONIC_GEAR: "电子齿轮",
    RunState.ELECTRONIC_CAM: "电子凸轮",
    RunState.PASSIVE_TORQUE: "被动恒转矩",
    RunState.DYNAMIC_TORQUE: "动态转矩",
    RunState.QUADRATIC_LOAD: "平方转矩",
    RunState.CONSTANT_POWER: "恒功率",
    RunState.FRICTION_LOAD: "摩擦负载",
    RunState.INERTIA_SIM: "惯量模拟",
    RunState.DUTY_PROFILE: "工况谱",
    RunState.IMPACT_LOAD: "冲击过载",
    RunState.STEP_DIR: "脉冲方向",
    RunState.ANALOG_INPUT: "模拟量",
    RunState.PWM_INPUT: "PWM输入",
    RunState.JOG: "点动",
    RunState.SAFE_TEACH: "安全示教",
    RunState.TEST_AGING: "老化测试",
    RunState.TEST_SWEEP_FREQ: "扫频测试",
    RunState.TEST_COGGING: "齿槽测试",
    RunState.TEST_FRICTION: "摩擦测试",
    RunState.TEST_INERTIA: "惯量测试",
    RunState.DIAGNOSTIC: "诊断",
    RunState.HIGH_SPEED_DAQ: "高速采集",
    RunState.SINGLE_STEP: "单步调试",
    RunState.PROFILE_POSITION: "轮廓位置",
}


# 防误触魔数
MAGIC_BOOTLOADER = 0xB00710AD
MAGIC_FACTORY_RESET = 0xFAC70F5F
MAGIC_SOFT_RESET = 0x5E7E7E5E
MAGIC_STORAGE_ERASE = 0x0AEA0001


def cmd_name(cmd: int) -> str:
    """返回命令名, 未知则返回十六进制"""
    try:
        return JmCmd(cmd).name
    except ValueError:
        return f"0x{cmd:02X}"


def err_name(err: int) -> str:
    """返回错误码名, 未知则返回十六进制"""
    try:
        return JmErr(err).name
    except ValueError:
        return f"0x{err:02X}"


def top_fsm_name(top_fsm: int) -> str:
    """返回顶层状态中文名, 未知则返回 (数值)"""
    try:
        return TOP_FSM_CN[TopFsm(top_fsm)]
    except (ValueError, KeyError):
        return f"({top_fsm})"


def run_state_name(run_state: int) -> str:
    """返回运行子状态中文名, 未知则返回 (数值)"""
    try:
        return RUN_STATE_CN[RunState(run_state)]
    except (ValueError, KeyError):
        return f"({run_state})"


# 运动子状态 (twin 扩展, 区别于固件 run_state 控制模式映射)
MOTION_STATE_CN = {
    0: "静止",
    1: "运动中",
    2: "减速中",
    3: "保持中",
    4: "制动中",
}


def motion_state_name(motion_state: int) -> str:
    """返回运动子状态中文名 (STANDSTILL/MOVING/DECEL/HOLDING/BRAKING)。"""
    return MOTION_STATE_CN.get(int(motion_state), f"({motion_state})")
