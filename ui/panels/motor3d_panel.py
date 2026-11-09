"""三维关节模型面板。

显示真实关节的三维总成: 外壳静止, 转子与输出端按减速比联动, 由实时反馈的
关节角与角速度驱动。

数据入口与二维转子视图一致: update_feedback(fb) 由主窗口在 _on_ui_tick 中调用,
内部按 60fps 做航位推算 —— 遥测帧率偏低时模型依然匀速顺滑, 收到真实角度后
再柔和收敛, 不会跳帧。

渲染走 QtQuick3D(QQuickWidget 嵌入), 由独立渲染线程提交 GPU, 不占用 Python
线程与 GIL, 与串口/CAN 轮询互不影响。

模型资产:
  resources/models/<model>/   —— 由 tools/cad/step_to_glb.py 从一个 STEP 总成导出
    model_config.json         —— 减速比/旋向/颜色/相机/文件名
    housing.glb               —— 静止件
    rotor.glb                 —— 转子(绕自身回转轴, 已归零)
    output.glb                —— 输出端(绕自身回转轴, 已归零)
可用环境变量 JM_MOTOR3D_DIR 临时指向别的资产目录(调试新机型用)。
"""

import json
import math
import os

from PyQt6.QtCore import Qt, QTimer, QElapsedTimer, QUrl
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel, QPushButton,
    QSizePolicy, QVBoxLayout, QWidget,
)

from ui.theme import theme

try:
    from PyQt6.QtQuickWidgets import QQuickWidget
except Exception:  # pragma: no cover - 缺 QtQuickWidgets 时降级为提示
    QQuickWidget = None


_ENV_DIR = "JM_MOTOR3D_DIR"
_DEFAULT_MODEL = "mj03"
_QML_NAME = "MotorView3D.qml"

_DEFAULT_CONFIG = {
    "ratio": 19.6,
    "direction": -1,
    "z_up": False,
    "camera": {"distance": 0.42, "yaw": -32, "pitch": 16},
    "ground": {"y": -0.002, "scale": 0.004},
    "parts": {
        "housing": {"file": "meshes/housing_mesh.mesh", "color": "#A6ADB8",
                    "metalness": 0.2, "roughness": 0.45},
        "rotor": {"file": "meshes/rotor_mesh.mesh", "color": "#3E93C4",
                  "metalness": 0.25, "roughness": 0.4},
        "output": {"file": "meshes/output_mesh.mesh", "color": "#D2A24E",
                   "metalness": 0.3, "roughness": 0.35},
    },
}


def _package_root() -> str:
    """ui/panels/motor3d_panel.py -> pyqt_gui 包根。"""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def asset_dir(model: str = _DEFAULT_MODEL) -> str:
    """资产目录: 环境变量优先(调试), 否则用打包内的 resources/models/<model>。"""
    override = os.environ.get(_ENV_DIR)
    if override:
        return override
    return os.path.join(_package_root(), "resources", "models", model)


class Motor3DPanel(QWidget):
    """三维模型子页。"""

    def __init__(self, model: str = _DEFAULT_MODEL, parent=None):
        super().__init__(parent)
        self._root = None
        self._ready = False

        self._ratio = float(_DEFAULT_CONFIG["ratio"])
        self._direction = -1
        self._tgt_out = 0.0
        self._omega = 0.0
        self._disp_out = 0.0
        self._clock = QElapsedTimer()
        self._clock.start()
        self._last_ms = self._clock.elapsed()

        cfg, self._dir = self._load_config(model)

        self._timer = QTimer(self)
        self._timer.setInterval(16)          # 60fps, 只做航位推算与两个属性写入
        self._timer.timeout.connect(self._tick)

        self._build_ui(cfg)
        self._create_view()

    # ---------------- 配置 ----------------
    def _load_config(self, model: str):
        d = asset_dir(model)
        path = os.path.join(d, "model_config.json")
        cfg = dict(_DEFAULT_CONFIG)
        if os.path.isfile(path):
            try:
                with open(path, encoding="utf-8") as f:
                    user = json.load(f)
                if isinstance(user, dict):
                    parts = dict(_DEFAULT_CONFIG["parts"])
                    parts.update(user.get("parts") or {})
                    cfg.update(user)
                    cfg["parts"] = parts
            except Exception:
                pass
        self._ratio = float(cfg.get("ratio") or _DEFAULT_CONFIG["ratio"])
        self._direction = -1 if int(cfg.get("direction") or -1) < 0 else 1
        return cfg, d

    # ---------------- 界面 ----------------
    def _build_ui(self, cfg):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 8)
        lay.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(8)

        title = QLabel("三维关节模型")
        title.setStyleSheet(
            f"font-family: 'Microsoft YaHei'; font-weight: bold;"
            f"color: {theme.hex('text_strong')};")
        bar.addWidget(title)

        bar.addWidget(QLabel("减速比"))
        self._ratio_box = QDoubleSpinBox()
        self._ratio_box.setRange(1.0, 500.0)
        self._ratio_box.setDecimals(3)
        self._ratio_box.setSingleStep(0.1)
        self._ratio_box.setValue(self._ratio)
        self._ratio_box.setFixedWidth(90)
        self._ratio_box.valueChanged.connect(self._on_ratio_changed)
        bar.addWidget(self._ratio_box)

        bar.addWidget(QLabel("旋向"))
        self._dir_box = QComboBox()
        self._dir_box.addItems(["正", "反"])
        self._dir_box.setCurrentIndex(0 if self._direction < 0 else 1)
        self._dir_box.setFixedWidth(64)
        self._dir_box.currentIndexChanged.connect(self._on_dir_changed)
        bar.addWidget(self._dir_box)

        self._housing_box = QCheckBox("外壳")
        self._housing_box.setChecked(True)
        self._housing_box.toggled.connect(
            lambda on: self._set_root_prop("housingVisible", bool(on)))
        bar.addWidget(self._housing_box)

        reset_btn = QPushButton("复位视角")
        reset_btn.setFixedWidth(84)
        reset_btn.clicked.connect(self._reset_camera)
        bar.addWidget(reset_btn)

        bar.addStretch()

        self._status = QLabel("")
        self._status.setStyleSheet(f"color: {theme.hex('muted')};")
        bar.addWidget(self._status)

        lay.addLayout(bar)

        self._host = QWidget()
        self._host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._host_layout = QVBoxLayout(self._host)
        self._host_layout.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self._host, 1)

        self._cfg = cfg
        self._reset_camera()

    def _create_view(self):
        if QQuickWidget is None:
            self._status.setText("缺少 QtQuick 模块，无法渲染三维视图")
            return
        qml = os.path.join(_package_root(), "ui", "qml", _QML_NAME)
        if not os.path.isfile(qml):
            self._status.setText(f"缺少 QML：{qml}")
            return

        view = QQuickWidget()
        view.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
        view.setClearColor(QColor(self._cfg.get("clear_color", "#0B1018")))
        # 打包后 Qt 的 qml 模块目录可能不在默认搜索路径里, 显式补一条
        try:
            import PyQt6
            qml_root = os.path.join(os.path.dirname(PyQt6.__file__), "Qt6", "qml")
            if os.path.isdir(qml_root):
                view.engine().addImportPath(qml_root)
        except Exception:
            pass
        view.statusChanged.connect(self._on_view_status)
        view.setSource(QUrl.fromLocalFile(qml))
        self._host_layout.addWidget(view)
        self._view = view
        self._root = view.rootObject()

        if self._root is None:
            self._status.setText("三维视图加载失败")
            return
        self._apply_assets()

    def _on_view_status(self, status):
        if QQuickWidget is None:
            return
        if status == QQuickWidget.Status.Error:
            errs = [e.toString() for e in self._view.errors()]
            self._status.setText("三维视图错误：" + " | ".join(errs[:2]))

    def _apply_assets(self):
        parts = self._cfg.get("parts") or {}
        missing = []
        mapping = (("housing", "housingSource", "housing"),
                   ("rotor", "rotorSource", "rotor"),
                   ("output", "outputSource", "output"))
        for key, prop, prefix in mapping:
            spec = parts.get(key) or {}
            path = os.path.join(self._dir, spec.get("file", ""))
            if not os.path.isfile(path):
                missing.append(os.path.basename(path) or key)
                continue
            self._root.setProperty(prop, QUrl.fromLocalFile(path))
            self._root.setProperty(prefix + "Color", QColor(spec.get("color", "#A6ADB8")))
            self._root.setProperty(prefix + "Metalness", float(spec.get("metalness", 0.2)))
            self._root.setProperty(prefix + "Roughness", float(spec.get("roughness", 0.45)))

        cam = self._cfg.get("camera") or {}
        ground = self._cfg.get("ground") or {}
        self._root.setProperty("zUp", bool(self._cfg.get("z_up")))
        self._root.setProperty("distance", float(cam.get("distance", 0.42)))
        self._root.setProperty("yaw", float(cam.get("yaw", -32)))
        self._root.setProperty("pitch", float(cam.get("pitch", 16)))
        self._root.setProperty("groundY", float(ground.get("y", -0.002)))
        self._root.setProperty("groundScale", float(ground.get("scale", 0.004)))
        self._root.setProperty("rotorDeg", 0.0)
        self._root.setProperty("outputDeg", 0.0)

        self._ready = bool(missing == [])
        if missing:
            self._status.setText("缺少模型文件：" + "、".join(missing))
        else:
            self._status.setText(f"减速比 {self._ratio:g} · 模型已加载")

    def _set_root_prop(self, name, value):
        if self._root is not None:
            self._root.setProperty(name, value)

    def _reset_camera(self):
        cam = (self._cfg.get("camera") or {})
        self._set_root_prop("distance", float(cam.get("distance", 0.42)))
        self._set_root_prop("yaw", float(cam.get("yaw", -32)))
        self._set_root_prop("pitch", float(cam.get("pitch", 16)))

    def _on_ratio_changed(self, v):
        self._ratio = float(v)
        if self._ready:
            self._status.setText(f"减速比 {self._ratio:g} · 模型已加载")

    def _on_dir_changed(self, idx):
        self._direction = -1 if idx == 0 else 1

    # ---------------- 数据 ----------------
    def update_feedback(self, fb):
        """接收一帧反馈: 关节角(rad)与角速度(rad/s)。"""
        self._tgt_out = float(getattr(fb, "pos", 0.0) or 0.0)
        self._omega = float(getattr(fb, "vel", 0.0) or 0.0)

    def showEvent(self, e):
        super().showEvent(e)
        # 切回本页时直接对齐当前位置, 避免从上次的角度慢慢转过来
        self._disp_out = self._tgt_out
        self._last_ms = self._clock.elapsed()
        self._timer.start()

    def hideEvent(self, e):
        super().hideEvent(e)
        self._timer.stop()

    def _tick(self):
        now = self._clock.elapsed()
        dt = (now - self._last_ms) / 1000.0
        self._last_ms = now
        if dt <= 0:
            return
        # 航位推算 + 向真实角度收敛(与二维转子视图同一套策略)
        self._disp_out += self._omega * dt
        err = math.atan2(math.sin(self._tgt_out - self._disp_out),
                         math.cos(self._tgt_out - self._disp_out))
        self._disp_out += err * min(1.0, dt * 3.0) * 0.25

        out_deg = math.degrees(self._disp_out)
        rotor_deg = out_deg * self._ratio * self._direction
        self._set_root_prop("outputDeg", out_deg)
        self._set_root_prop("rotorDeg", rotor_deg)
