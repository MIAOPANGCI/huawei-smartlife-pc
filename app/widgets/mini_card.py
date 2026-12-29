"""紧凑设备卡片：托盘面板与桌面挂件共用。

比主界面卡片更小（默认 152×62），只保留「名称 + 房间·状态 + 电源键」，
在 300px 宽的浮层里也能一眼看清。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QFrame, QHBoxLayout, QSizePolicy, QVBoxLayout, QWidget

from huawei_smartlife.models import Device

from .. import device_spec
from ..device_spec import switch_state_of
from ..theme import theme, to_qcolor
from . import fluent_chrome
from .controls import PowerButton
from .labels import ElidedLabel

CARD_WIDTH = 152
CARD_HEIGHT = 62
CARD_RADIUS = 8


class MiniDeviceCard(QFrame):
    """紧凑设备卡。

    只响应电源键：托盘浮层和桌面挂件是「快速开关」的场景，点卡片弹详情
    会打断这个流程（还容易误触），所以整卡不做点击响应。
    """

    power_requested = Signal(str)

    def __init__(
        self,
        device: Device,
        width: int = CARD_WIDTH,
        height: int = CARD_HEIGHT,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dev_id = device.dev_id
        self._hovered = False
        self.setObjectName("MiniCard")
        self.setFixedSize(width, height)
        self.setAttribute(Qt.WA_Hover, True)
        # 底色自己画（要跟着云母/亚克力材质走），别让 QSS 再铺一层不透明底
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Fixed)
        self.setProperty("offline", "false")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(11, 8, 9, 8)
        layout.setSpacing(6)

        text_host = QWidget()
        text_box = QVBoxLayout(text_host)
        text_box.setContentsMargins(0, 0, 0, 0)
        text_box.setSpacing(3)
        text_box.addStretch(1)

        self._name = ElidedLabel("设备")
        self._name.setObjectName("MiniCardTitle")
        text_box.addWidget(self._name)

        self._meta = ElidedLabel("")
        self._meta.setObjectName("MiniCardMeta")
        text_box.addWidget(self._meta)
        text_box.addStretch(1)

        layout.addWidget(text_host, 1)

        self._power = PowerButton("unknown", 24)
        self._power.setCursor(Qt.PointingHandCursor)
        self._power.toggled_requested.connect(
            lambda _state: self.power_requested.emit(self._dev_id)
        )
        layout.addWidget(self._power, 0, Qt.AlignVCenter)

        self.update_device(device)

    def update_device(self, device: Device) -> None:
        self._dev_id = device.dev_id
        self._name.setText(device.name or device.dev_id)
        self._name.setToolTip(device.name or device.dev_id)

        room = device.room_name or "未分配房间"
        state_text = {True: "在线", False: "离线", None: "待同步"}[device.online]
        self._meta.setText(f"{room} · {state_text}")

        found = device_spec.find_switch_service(device)
        if found is not None:
            self._power.set_state(switch_state_of(found[2]))
            self._power.setVisible(True)
        else:
            self._power.setVisible(False)

        self.setProperty("offline", "true" if device.online is False else "false")
        self.update()

    @property
    def dev_id(self) -> str:
        return self._dev_id

    # ---------- 绘制 ----------
    def enterEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def _card_colors(self) -> tuple[QColor, QColor]:
        """返回 (底色, 描边色)：纯色模式用实色，云母/亚克力模式用半透明玻璃底。"""
        palette = theme().palette
        offline = self.property("offline") == "true"
        hovered = self._hovered
        if fluent_chrome.material_active():
            if palette.mode == "dark":
                if offline:
                    return QColor(255, 255, 255, 11), QColor(255, 255, 255, 20)
                if hovered:
                    return QColor(255, 255, 255, 26), QColor(255, 255, 255, 42)
                return QColor(255, 255, 255, 16), QColor(255, 255, 255, 26)
            if offline:
                fill = QColor(palette.surface)
                fill.setAlpha(110)
                return fill, to_qcolor(palette.border_soft)
            if hovered:
                fill = QColor(palette.surface)
                fill.setAlpha(215)
                return fill, to_qcolor(palette.border)
            fill = QColor(palette.surface)
            fill.setAlpha(150)
            return fill, to_qcolor(palette.border)
        if offline:
            fill = palette.surface_2 if hovered else palette.surface
            return to_qcolor(fill), to_qcolor(palette.border_soft)
        if hovered:
            return to_qcolor(palette.surface_3), to_qcolor(palette.border)
        return to_qcolor(palette.surface_2), to_qcolor(palette.border)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(
            float(rect.x()),
            float(rect.y()),
            float(rect.width()),
            float(rect.height()),
            CARD_RADIUS,
            CARD_RADIUS,
        )
        fill, border = self._card_colors()
        painter.fillPath(path, fill)
        painter.setPen(QPen(border, 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        painter.end()


