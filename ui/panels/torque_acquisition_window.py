"""Display the torque sensor's RS485 active upload stream."""

import time

import numpy as np
import serial
from PyQt6.QtCore import QByteArray, Qt, QTimer
from PyQt6.QtGui import QIntValidator
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QGroupBox, QHBoxLayout, QLabel, QPushButton,
    QSpinBox, QVBoxLayout, QWidget,
)

from core.torque_rs485 import TorqueRs485Decoder
from transport.serial_transport import SerialTransport
from ui import layout_store
from ui.panels.plot_panel import _SeriesBuffer
from ui.theme import theme

try:
    import pyqtgraph as pg
except ImportError:
    pg = None


class TorqueAcquisitionWindow(QWidget):
    _SETTINGS_KEY = "torque_rs485"
    _DEFAULT_BAUD = 38400
    _DEFAULT_SECONDS = 10.0
    _MAX_SECONDS = 120.0
    _HISTORY_POINTS = 150_000  # 120 s at 1 kHz, with room for bursts.
    _POLL_MS = 33
    _STALE_S = 2.0
    _MAX_BAUD = 10000000
    _CHANNELS = (
        ("转速波形", "rpm", "plot_vel"),
        ("扭矩波形", "N·m", "plot_pos"),
        ("机械功率曲线", "W", "plot_power"),
    )

    def __init__(self, motor_serial_port):
        super().__init__(None, Qt.WindowType.Window)
        self.setWindowTitle("扭矩采集")
        self.resize(860, 680)
        self._motor_serial_port = motor_serial_port
        self._serial = None
        self._decoder = None
        self._history = tuple(_SeriesBuffer(self._HISTORY_POINTS) for _ in self._CHANNELS)
        self._last_sample_at = None
        self._opened_at = 0.0
        self._last_poll_at = 0.0
        self._timer = QTimer(self, interval=self._POLL_MS)
        self._timer.timeout.connect(self._poll_serial)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.addWidget(self._build_connection())
        self._plots = []
        self._curves = []
        self._readouts = []
        self._build_charts(layout)
        self._restore_settings()
        self._display_seconds.valueChanged.connect(self._draw_curves)
        self._draw_curves()
        theme.changed.connect(self.apply_theme)
        self.apply_theme()

    def _build_connection(self) -> QGroupBox:
        group = QGroupBox("RS485 采集设置")
        layout = QVBoxLayout(group)
        layout.setSpacing(6)

        self._port = QComboBox()
        self._port.setMinimumContentsLength(8)
        self._port.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self._port.setPlaceholderText("选择串口")
        self._port.setToolTip("选择 USB 转 RS485 对应的串口。")
        self._refresh = QPushButton("刷新")
        self._refresh.clicked.connect(self._refresh_ports)
        self._baud = QComboBox()
        self._baud.addItems(["9600", "14400", "19200", "38400", "57600", "115200"])
        self._baud.setMinimumContentsLength(8)
        self._baud.setEditable(True)
        baud_edit = self._baud.lineEdit()
        baud_edit.setMaxLength(8)
        baud_edit.setValidator(QIntValidator(1, self._MAX_BAUD, self))
        self._baud.setCurrentText(str(self._DEFAULT_BAUD))
        self._serial_format = self._selector([
            (f"8{parity}{stopbits}", (parity, stopbits))
            for parity in (serial.PARITY_NONE, serial.PARITY_EVEN, serial.PARITY_ODD)
            for stopbits in (1, 2)
        ])
        self._serial_format.setMinimumWidth(72)
        self._serial_format.setToolTip("按数据位、校验位、停止位排列。N 为无校验，E 为偶校验，O 为奇校验。")
        self._connect = QPushButton("连接")
        self._connect.setMinimumWidth(84)
        self._connect.setToolTip("以 8 数据位接收传感器的 HEX 主动上报。")
        self._connect.clicked.connect(self._toggle_connection)

        self._torque_decimals = self._decimal_places(4, 3, "扭矩")
        self._speed_decimals = self._decimal_places(3, 0, "转速")
        self._pin = QCheckBox("置顶")
        self._pin.setToolTip("让扭矩采集窗口始终显示在其他窗口前方。")
        self._pin.toggled.connect(self._set_always_on_top)
        self._display_seconds = QDoubleSpinBox()
        self._display_seconds.setDecimals(1)
        self._display_seconds.setRange(0.5, self._MAX_SECONDS)
        self._display_seconds.setSingleStep(0.5)
        self._display_seconds.setValue(self._DEFAULT_SECONDS)
        self._display_seconds.setSuffix(" s")
        self._display_seconds.setMinimumWidth(108)
        self._display_seconds.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._display_seconds.setKeyboardTracking(False)
        self._display_seconds.setToolTip("设置三个波形共用的横轴时长，采集中可调整。")
        self._status = QLabel("未连接")
        self._status.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._status.setMinimumWidth(self._status.fontMetrics().horizontalAdvance("串口用于电机连接"))

        connection = QHBoxLayout()
        connection.setSpacing(6)
        connection.addWidget(self._label("串口", self._port))
        connection.addWidget(self._port)
        connection.addWidget(self._refresh)
        connection.addSpacing(6)
        connection.addWidget(self._label("波特率", self._baud))
        connection.addWidget(self._baud)
        connection.addSpacing(6)
        connection.addWidget(self._label("串口格式", self._serial_format))
        connection.addWidget(self._serial_format)
        connection.addSpacing(6)
        connection.addWidget(self._connect)
        connection.addStretch()
        connection.addWidget(self._status)
        layout.addLayout(connection)

        settings = QHBoxLayout()
        settings.setSpacing(6)
        settings.addWidget(self._label("扭矩小数位", self._torque_decimals))
        settings.addWidget(self._torque_decimals)
        settings.addSpacing(6)
        settings.addWidget(self._label("转速小数位", self._speed_decimals))
        settings.addWidget(self._speed_decimals)
        settings.addStretch()
        settings.addWidget(self._pin)
        settings.addSpacing(6)
        settings.addWidget(self._label("显示时长", self._display_seconds))
        settings.addWidget(self._display_seconds)
        layout.addLayout(settings)
        self._connection_inputs = (
            self._port, self._refresh, self._baud, self._serial_format,
            self._torque_decimals, self._speed_decimals,
        )
        for control in (*self._connection_inputs, self._connect, self._pin, self._display_seconds):
            control.setMinimumHeight(28)
        return group

    @staticmethod
    def _selector(items) -> QComboBox:
        combo = QComboBox()
        for label, value in items:
            combo.addItem(label, value)
        return combo

    @staticmethod
    def _label(text, buddy) -> QLabel:
        label = QLabel(text)
        label.setBuddy(buddy)
        buddy.setAccessibleName(text)
        return label

    @staticmethod
    def _decimal_places(maximum: int, value: int, channel: str) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(0, maximum)
        spin.setValue(value)
        spin.setMinimumWidth(56)
        spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        spin.setToolTip(f"用于上位机换算，请与传感器的{channel}小数位一致。")
        return spin

    def _build_charts(self, layout):
        for name, unit, _color in self._CHANNELS:
            header = QHBoxLayout()
            label = QLabel(name)
            readout = QLabel()
            readout.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            font = readout.font()
            font.setBold(True)
            readout.setFont(font)
            self._readouts.append(readout)
            header.addWidget(label)
            header.addStretch()
            header.addWidget(readout)
            layout.addLayout(header)

            if pg is None:
                continue
            chart = pg.PlotWidget()
            chart.setMinimumHeight(84)
            chart.showGrid(x=True, y=True, alpha=0.22)
            chart.setMenuEnabled(False)
            chart.getPlotItem().hideButtons()
            chart.setMouseEnabled(x=False, y=False)
            chart.setLabel("left", unit)
            value_axis = chart.getAxis("left")
            value_axis.enableAutoSIPrefix(False)
            value_axis.setWidth(60)
            chart.setDownsampling(auto=True, mode="peak")
            chart.disableAutoRange(axis="x")
            if self._plots:
                chart.setXLink(self._plots[0])
            self._plots.append(chart)
            self._curves.append(chart.plot(connect="finite"))
            layout.addWidget(chart, 1)

        self._update_readouts()
        if self._plots:
            self._plots[-1].setToolTip("机械功率由同一帧扭矩和转速计算，P = T × 2π × n / 60。")
            time_label = QLabel("时间 (s)")
            time_label.setToolTip("从连接串口开始，以电脑接收时间计量。")
            layout.addWidget(time_label, alignment=Qt.AlignmentFlag.AlignHCenter)
        else:
            layout.addWidget(QLabel("缺少 pyqtgraph，无法显示曲线"))

    def apply_theme(self, _name=None):
        for plot, curve, (_name, _unit, color) in zip(self._plots, self._curves, self._CHANNELS):
            plot.setBackground(theme.hex("plot_bg"))
            curve.setPen(pg.mkPen(theme.hex(color), width=2))
            for axis_name in ("left", "bottom"):
                axis = plot.getAxis(axis_name)
                axis.setPen(theme.c("muted"))
                axis.setTextPen(theme.c("text"))

    def _restore_settings(self):
        settings = layout_store.get_meta(self._SETTINGS_KEY, {})
        if not isinstance(settings, dict):
            settings = {}
        self._refresh_ports(str(settings.get("port") or ""))
        baud = str(settings.get("baudrate", ""))
        if self._parse_baud(baud) is not None:
            self._baud.setCurrentText(baud)
        parity = settings.get("parity", serial.PARITY_NONE)
        stopbits = settings.get("stopbits", 1)
        if stopbits in (1, 2):
            index = self._serial_format.findText(f"8{parity}{int(stopbits)}")
            if index >= 0:
                self._serial_format.setCurrentIndex(index)
        for key, spin in (("torque_decimals", self._torque_decimals),
                          ("speed_decimals", self._speed_decimals)):
            value = settings.get(key)
            if isinstance(value, int) and spin.minimum() <= value <= spin.maximum():
                spin.setValue(value)
        duration = settings.get("display_seconds")
        if (isinstance(duration, (int, float))
                and self._display_seconds.minimum() <= duration <= self._MAX_SECONDS):
            self._display_seconds.setValue(duration)
        self._pin.setChecked(settings.get("always_on_top") is True)
        geometry = settings.get("geometry")
        if isinstance(geometry, str):
            self.restoreGeometry(QByteArray.fromBase64(geometry.encode("utf-8")))

    def _set_always_on_top(self, enabled: bool):
        was_visible = self.isVisible()
        geometry = self.saveGeometry()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if was_visible:
            # Changing a top-level window flag hides the window in Qt.
            self.restoreGeometry(geometry)
            self.show()

    def _save_settings(self, **connection):
        settings = layout_store.get_meta(self._SETTINGS_KEY, {})
        if not isinstance(settings, dict):
            settings = {}
        settings.update(connection, display_seconds=self._display_seconds.value())
        layout_store.set_meta(self._SETTINGS_KEY, settings)

    def _refresh_ports(self, preferred=""):
        selected = preferred or self._port.currentText()
        try:
            ports = SerialTransport.list_ports()
        except OSError as exc:
            self._set_status("枚举失败", str(exc))
            return
        self._port.clear()
        for index, (name, description) in enumerate(ports):
            self._port.addItem(name)
            self._port.setItemData(index, description, Qt.ItemDataRole.ToolTipRole)
        self._port.setCurrentIndex(self._port.findText(selected))

    def uses_port(self, port: str) -> bool:
        return self._serial is not None and self._serial.port.casefold() == port.casefold()

    @classmethod
    def _parse_baud(cls, text: str) -> int | None:
        if not text.isascii() or not text.isdigit() or len(text) > 8:
            return None
        value = int(text)
        return value if 1 <= value <= cls._MAX_BAUD else None

    def _toggle_connection(self):
        if self._serial is not None:
            self._disconnect()
            return
        port = self._port.currentText()
        if not port:
            self._set_status("请选择串口")
            return
        if port.casefold() == self._motor_serial_port().casefold():
            self._set_status("串口用于电机连接")
            return
        baud = self._parse_baud(self._baud.currentText())
        if baud is None:
            self._set_status("波特率无效")
            return
        parity, stopbits = self._serial_format.currentData()
        serial_settings = {
            "port": port,
            "baudrate": baud,
            "bytesize": serial.EIGHTBITS,
            "parity": parity,
            "stopbits": stopbits,
        }
        try:
            self._serial = serial.Serial(**serial_settings, timeout=0)
        except (OSError, ValueError) as exc:
            self._set_status("串口打开失败", str(exc))
            return
        decimals = {
            "torque_decimals": self._torque_decimals.value(),
            "speed_decimals": self._speed_decimals.value(),
        }
        self._decoder = TorqueRs485Decoder(**decimals)
        for series in self._history:
            series.clear()
        self._last_sample_at = None
        self._opened_at = self._last_poll_at = time.monotonic()
        self._draw_curves()
        self._update_readouts()
        self._set_connected(True)
        self._set_status("等待上报")
        self._timer.start()
        self._save_settings(**serial_settings, **decimals)

    def _set_connected(self, connected):
        for widget in self._connection_inputs:
            widget.setEnabled(not connected)
        self._connect.setText("断开" if connected else "连接")

    def _set_status(self, text, details=""):
        self._status.setText(text)
        self._status.setToolTip(details)

    def _disconnect(self, status="未连接", details=""):
        self._timer.stop()
        port, self._serial = self._serial, None
        self._decoder = None
        if port is not None:
            try:
                port.close()
            except OSError as exc:
                status, details = "关闭串口失败", str(exc)
        self._set_connected(False)
        self._update_readouts()
        self._set_status(status, details)

    def _poll_serial(self):
        if self._serial is None:
            return
        try:
            available = min(self._serial.in_waiting, 65536)
            data = self._serial.read(available) if available else b""
        except OSError as exc:
            self._disconnect("串口异常", str(exc))
            return
        now = time.monotonic()
        previous_poll = self._last_poll_at
        self._last_poll_at = now
        samples = self._decoder.feed(data) if data else []
        if samples:
            self._append_samples(samples, previous_poll, now)
            self._last_sample_at = now
            self._set_status("采集中")
            self._update_readouts(samples[-1])
            self._draw_curves()
        elif now - (self._last_sample_at or self._opened_at) >= self._STALE_S:
            self._update_readouts()
            if self._last_sample_at is None and self._decoder.rejected_bytes:
                self._set_status("报文校验失败", "检查波特率、串口格式及传感器的 HEX 主动上报模式。")
            else:
                self._set_status("数据超时")

    def _append_samples(self, samples, previous_poll, now):
        # RS485 frames have no timestamp. Space the batch within its receive interval.
        start = previous_poll - self._opened_at
        elapsed = now - self._opened_at
        timestamps = np.linspace(start, elapsed, len(samples) + 1, dtype=np.float32)[1:]
        after_timeout = (self._last_sample_at is not None
                         and previous_poll - self._last_sample_at >= self._STALE_S)
        for series, values in zip(self._history, np.asarray(samples, dtype=np.float32).T):
            if after_timeout:
                series.append(start, np.nan)
            series.append_batch(timestamps, values)

    def _update_readouts(self, values=None):
        if values is None:
            for readout, (_name, unit, _color) in zip(self._readouts, self._CHANNELS):
                readout.setText(f"— {unit}")
        else:
            decimals = (self._speed_decimals.value(), self._torque_decimals.value())
            for readout, (_name, unit, _color), value, places in zip(
                self._readouts, self._CHANNELS, values, (*decimals, 2),
            ):
                readout.setText(f"{value:.{places}f} {unit}")

    def _draw_curves(self):
        if not self._plots:
            return
        duration = self._display_seconds.value()
        elapsed = (self._last_sample_at or self._opened_at) - self._opened_at
        end = max(duration, elapsed)
        start = end - duration
        for curve, series in zip(self._curves, self._history):
            curve.setData(*series.arrays_view(idx_min=start))
        self._plots[0].setXRange(start, end, padding=0)

    def showEvent(self, event):
        super().showEvent(event)
        if self._serial is None:
            self._refresh_ports()

    def closeEvent(self, event):
        self._disconnect()
        self._save_settings(always_on_top=self._pin.isChecked(),
                            geometry=bytes(self.saveGeometry().toBase64()).decode("ascii"))
        super().closeEvent(event)
