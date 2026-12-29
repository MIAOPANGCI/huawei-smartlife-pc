"""设备卡片（Fluent 风格）：主界面网格中的单个设备。

布局：
    ┌──────────────────────────────────┐
    │  ◯   设备名称            (电源)  │
    │      房间 · 在线                 │
    └──────────────────────────────────┘
宽高由外层网格决定（高度固定，宽度由看板按窗口宽度算）。
点击卡片空白处 → 设备详情；点电源键 → 直接开关。
外观自己画（不依赖 QSS），这样换主题只需要重绘。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from huawei_smartlife.models import Device

from .. import device_spec
from ..device_spec import switch_state_of
from ..theme import theme, to_qcolor
from . import fluent_chrome
from .controls import PowerButton
from .icons import DeviceGlyph
from .labels import ElidedLabel

CARD_HEIGHT = 80
CARD_MIN_WIDTH = 190
_POWER_SIZE = 30


class DeviceCard(QFrame):
    """单个设备卡片。"""

    clicked = Signal(str)          # dev_id
    power_requested = Signal(str)  # dev_id：请求切换主开关

    def __init__(self, device: Device, width: int = 232, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dev_id = device.dev_id
        self._hovered = False
        self.setFixedHeight(CARD_HEIGHT)
        self.setFixedWidth(width)
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setProperty("selected", "false")
        self.setProperty("offline", "false")

        self._build()
        self.update_device(device)

    # ---------- 构建 ----------
    def _build(self) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(16, 0, 14, 0)
        layout.setSpacing(12)

        self._glyph = DeviceGlyph("generic", 28, True)
        layout.addWidget(self._glyph, 0, Qt.AlignVCenter)

        text_host = QWidget()
        text_host.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        text_host.setStyleSheet("background: transparent;")
        text_box = QVBoxLayout(text_host)
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(2)
        text_box.addStretch(1)

        self._name = ElidedLabel("设备")
        text_box.addWidget(self._name)

        self._meta = ElidedLabel("")
        text_box.addWidget(self._meta)
        text_box.addStretch(1)

        layout.addWidget(text_host, 1)

        self._power = PowerButton("unknown", _POWER_SIZE)
        self._power.setCursor(Qt.PointingHandCursor)
        self._power.toggled_requested.connect(
            lambda _state: self.power_requested.emit(self._dev_id)
        )
        layout.addWidget(self._power, 0, Qt.AlignVCenter)

    # ---------- 更新 ----------
    def update_device(self, device: Device) -> None:
        """按设备最新状态刷新卡片。"""
        self._dev_id = device.dev_id
        online = device.online
        self._glyph.set_device(device_spec.device_kind(device), online is not False)

        self._name.setText(device.name or device.dev_id)
        self._name.setToolTip(device.name or device.dev_id)

        room = device.room_name or "未分配房间"
        status_text = {True: "在线", False: "离线", None: "待同步"}[online]
        self._meta.setText(f"{room} · {status_text}")

        found = device_spec.find_switch_service(device)
        if found is not None:
            self._power.set_state(switch_state_of(found[2]))
            self._power.setVisible(True)
        else:
            self._power.setVisible(False)

        self.setProperty("offline", "true" if online is False else "false")
        self._refresh_style()

    def apply_theme(self) -> None:
        """主题切换后刷新卡片上的文字色（_refresh_style 读的是当前调色板）。"""
        self._refresh_style()

    def _refresh_style(self) -> None:
        palette = theme().palette
        offline = self.property("offline") == "true"
        self._name.setStyleSheet(
            f"color: {palette.text_3 if offline else palette.text};"
            "font-size: 14px; font-weight: 600; background: transparent;"
        )
        self._meta.setStyleSheet(
            f"color: {palette.text_3}; font-size: 12px; background: transparent;"
        )
        self.update()

    def set_selected(self, selected: bool) -> None:
        value = "true" if selected else "false"
        if self.property("selected") == value:
            return
        self.setProperty("selected", value)
        self.update()

    @property
    def dev_id(self) -> str:
        return self._dev_id

    # ---------- 绘制 ----------
    def enterEvent(self, event: QEvent) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = theme().palette
        selected = self.property("selected") == "true"
        rect = self.rect().adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 8, 8)

        if fluent_chrome.material_active():
            # 云母 / 亚克力模式：卡片用半透明玻璃底（WinUI 的 LayerFill），
            # 让底下的系统材质透出来，而不是一块不透明的灰块
            if palette.mode == "dark":
                if selected:
                    fill = QColor(255, 255, 255, 36)
                    border = to_qcolor(palette.accent)
                elif self._hovered:
                    fill = QColor(255, 255, 255, 26)
                    border = QColor(255, 255, 255, 42)
                else:
                    fill = QColor(255, 255, 255, 16)
                    border = QColor(255, 255, 255, 26)
            else:
                if selected:
                    fill = QColor(palette.surface_3)
                    fill.setAlpha(225)
                    border = to_qcolor(palette.accent)
                elif self._hovered:
                    fill = QColor(palette.surface)
                    fill.setAlpha(235)
                    border = to_qcolor(palette.border)
                else:
                    fill = QColor(palette.surface)
                    fill.setAlpha(185)
                    border = to_qcolor(palette.card_border)
        elif selected:
            # 选中 = 提亮一档底色 + 2px 强调色描边。
            # 别拿 accent_soft（18% 半透明强调色）铺满整张卡：深色底上叠出来
            # 是发暗的猪肝红，看着像"黑乎乎"的脏块。
            fill = to_qcolor(palette.surface_3)
            border = to_qcolor(palette.accent)
        elif self._hovered:
            fill = to_qcolor(palette.surface_2)
            border = to_qcolor(palette.border)
        else:
            fill = to_qcolor(palette.surface)
            border = to_qcolor(palette.card_border)
        painter.fillPath(path, fill)
        pen = QPen(border, 2.0 if selected else 1.0)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        painter.end()

    # ---------- 交互 ----------
    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit(self._dev_id)
        super().mouseReleaseEvent(event)
