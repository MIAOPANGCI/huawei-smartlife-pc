"""设备自选与排序对话框（Fluent 重做）：托盘面板 / 桌面挂件 / 磁贴共用。

左侧是「已显示」列表（顺序即展示顺序，可拖动也可用按钮上下移动），
右侧是「可选设备」（点一下就加进左侧）。

外壳与设置对话框一致：无边框 + 自绘 8px 圆角面板；按钮/文字走 FluentQt。
"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen

import fluentqt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from huawei_smartlife.models import Device

from ..theme import theme
from ..widgets.glyph_icons import make_icon

DEV_ID_ROLE = Qt.UserRole + 1


def _list_qss() -> str:
    pal = theme().palette
    return (
        "QListWidget {"
        f" background: {pal.surface_2};"
        f" border: 1px solid {pal.border_soft};"
        " border-radius: 6px; outline: 0; padding: 4px; }"
        "QListWidget::item {"
        " background: transparent; border: 1px solid transparent;"
        " border-radius: 4px; padding: 7px 8px; margin: 1px 0;"
        f" color: {pal.text}; font-size: 12px; }}"
        "QListWidget::item:hover {"
        f" background: {pal.surface_3}; }}"
        "QListWidget::item:selected {"
        f" background: {pal.accent_soft}; border-color: {pal.accent_line};"
        f" color: {pal.text}; }}"
        "QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }"
        "QScrollBar::handle:vertical {"
        " background: rgba(128,128,128,0.45); border-radius: 4px; min-height: 24px; }"
        "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
    )


class DevicePickerDialog(QDialog):
    """选择「哪些设备显示」以及「按什么顺序显示」。"""

    def __init__(
        self,
        title: str,
        devices: list[Device],
        selected_ids: list[str],
        max_count: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setMinimumSize(700, 480)
        self.resize(740, 520)
        self._drag_offset: QPoint | None = None

        self._devices = {device.dev_id: device for device in devices}
        self._max_count = max_count
        self._title_text = title

        self._build()
        self._fill(selected_ids)

    # ==================================================================
    # 外壳：Fluent 圆角面板 + 可拖动
    # ==================================================================
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pal = theme().palette
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        painter.fillPath(path, QColor(pal.bg_elev))
        painter.setPen(QPen(QColor(pal.border), 1))
        painter.drawPath(path)
        painter.end()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and event.position().y() < 56:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        self._drag_offset = None
        super().mouseReleaseEvent(event)

    # ==================================================================
    # 构建
    # ==================================================================
    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        shell = QWidget()
        shell.setStyleSheet("background: transparent;")
        outer.addWidget(shell)
        box = QVBoxLayout(shell)
        box.setContentsMargins(24, 18, 24, 16)
        box.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(8)
        title = fluentqt.Label(self._title_text, shell)
        title.setStyleSheet(
            f"font-size: 20px; font-weight: 600; color: {theme().palette.text};"
        )
        head.addWidget(title)
        head.addStretch(1)
        close = fluentqt.Button(shell)
        close.setFluentStyle(fluentqt.Button.ButtonStyle.Subtle)
        close.setText("✕")
        close.setFixedSize(34, 30)
        close.setToolTip("关闭")
        close.setCursor(Qt.PointingHandCursor)
        close.clicked.connect(self.reject)
        head.addWidget(close)
        box.addLayout(head)

        limit_text = f"，最多 {self._max_count} 个" if self._max_count else ""
        hint = QLabel(
            f"左列是显示内容与顺序（可拖动排序）{limit_text}；右列是尚未加入的设备，点击即加入。"
        )
        hint.setStyleSheet(
            f"font-size: 12px; color: {theme().palette.text_2}; background: transparent;"
        )
        hint.setWordWrap(True)
        box.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(10)
        body.addWidget(self._build_selected_column(), 1)
        body.addWidget(self._build_actions(), 0)
        body.addWidget(self._build_available_column(), 1)
        box.addLayout(body, 1)

        box.addLayout(self._build_footer())

    def _section_label(self, text: str, parent: QWidget) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet(
            f"font-size: 12px; font-weight: 600; color: {theme().palette.text_2};"
            " background: transparent;"
        )
        return label

    def _hint_label(self, parent: QWidget) -> QLabel:
        label = QLabel("")
        label.setStyleSheet(
            f"font-size: 11px; color: {theme().palette.text_3}; background: transparent;"
        )
        return label

    def _build_selected_column(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        layout.addWidget(self._section_label("已显示（按顺序）", box))

        self._selected = QListWidget()
        self._selected.setStyleSheet(_list_qss())
        self._selected.setSelectionMode(QAbstractItemView.SingleSelection)
        self._selected.setDragDropMode(QAbstractItemView.InternalMove)
        self._selected.setDefaultDropAction(Qt.MoveAction)
        self._selected.setIconSize(QSize(18, 18))
        self._selected.setAlternatingRowColors(False)
        self._selected.itemDoubleClicked.connect(lambda _item: self._remove_current())
        layout.addWidget(self._selected, 1)

        self._selected_hint = self._hint_label(box)
        layout.addWidget(self._selected_hint)
        return box

    def _build_available_column(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        layout.addWidget(self._section_label("可选设备", box))

        self._available = QListWidget()
        self._available.setStyleSheet(_list_qss())
        self._available.setSelectionMode(QAbstractItemView.SingleSelection)
        self._available.setIconSize(QSize(18, 18))
        self._available.itemDoubleClicked.connect(lambda _item: self._add_current())
        layout.addWidget(self._available, 1)

        self._available_hint = self._hint_label(box)
        layout.addWidget(self._available_hint)
        return box

    def _build_actions(self) -> QWidget:
        box = QWidget()
        box.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 22, 0, 0)
        layout.setSpacing(6)
        layout.addStretch(1)

        self._add_btn = self._action_button("plus", "加入", self._add_current)
        layout.addWidget(self._add_btn)

        self._remove_btn = self._action_button("minus", "移出", self._remove_current)
        layout.addWidget(self._remove_btn)

        divider = QWidget()
        divider.setFixedHeight(1)
        divider.setStyleSheet(
            f"background: {theme().palette.border_soft}; border: none;"
        )
        layout.addWidget(divider)

        self._up_btn = self._action_button("chevron_up", "上移", lambda: self._move(-1))
        layout.addWidget(self._up_btn)

        self._down_btn = self._action_button("chevron_down", "下移", lambda: self._move(1))
        layout.addWidget(self._down_btn)
        layout.addStretch(1)
        return box

    def _action_button(self, icon: str, text: str, slot) -> QPushButton:
        """图标 + 文字：只放图标在这个尺寸下几乎看不出含义。"""
        button = fluentqt.Button(f" {text}", self)
        button.setFluentStyle(fluentqt.Button.ButtonStyle.Standard)
        button.setFixedSize(84, 32)
        button.setIconSize(QSize(13, 13))
        button.setIcon(make_icon(icon, theme().palette.text_2, 13, width=1.8))
        button.setToolTip(text)
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(slot)
        return button

    def _build_footer(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)

        reset = fluentqt.Button("恢复默认", self)
        reset.setFluentStyle(fluentqt.Button.ButtonStyle.Subtle)
        reset.setCursor(Qt.PointingHandCursor)
        reset.setToolTip("清空自选，改回自动排序（在线优先）")
        reset.clicked.connect(self._reset_default)
        row.addWidget(reset)

        row.addStretch(1)

        cancel = fluentqt.Button("取消", self)
        cancel.setFluentStyle(fluentqt.Button.ButtonStyle.Standard)
        cancel.setMinimumWidth(84)
        cancel.setCursor(Qt.PointingHandCursor)
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)

        save = fluentqt.Button("保存", self)
        save.setFluentStyle(fluentqt.Button.ButtonStyle.Accent)
        save.setMinimumWidth(84)
        save.setCursor(Qt.PointingHandCursor)
        save.setDefault(True)
        save.clicked.connect(self.accept)
        row.addWidget(save)
        return row

    # ==================================================================
    # 数据填充
    # ==================================================================
    def _fill(self, selected_ids: list[str]) -> None:
        self._selected.clear()
        seen: set[str] = set()
        for dev_id in selected_ids:
            device = self._devices.get(dev_id)
            if device is None or dev_id in seen:
                continue
            seen.add(dev_id)
            self._selected.addItem(self._make_item(device))

        for device in self._devices.values():
            if device.dev_id in seen:
                continue
            self._available.addItem(self._make_item(device))

        self._refresh_hints()

    def _make_item(self, device: Device) -> QListWidgetItem:
        room = device.room_name or "未分配"
        state = {True: "在线", False: "离线", None: "待同步"}[device.online]
        name = device.name or device.dev_id
        # 列表宽度有限：只显示「名称 · 房间」，完整信息放 tooltip，否则文字被裁
        item = QListWidgetItem(f"{name}  ·  {room}")
        item.setData(DEV_ID_ROLE, device.dev_id)
        item.setToolTip(f"{name}\n{room} · {state}\n型号：{device.model or '未知'}")
        if device.online is False:
            item.setForeground(QColor(theme().palette.text_3))
        return item

    def _refresh_hints(self) -> None:
        chosen = self._selected.count()
        if self._max_count:
            self._selected_hint.setText(f"已选 {chosen} / {self._max_count}")
        else:
            self._selected_hint.setText(f"已选 {chosen} 个")
        self._available_hint.setText(f"可选 {self._available.count()} 个")
        full = self._max_count is not None and chosen >= self._max_count
        self._add_btn.setEnabled(not full and self._available.count() > 0)

    # ==================================================================
    # 交互
    # ==================================================================
    def _add_current(self) -> None:
        item = self._available.currentItem()
        if item is None:
            return
        if self._max_count is not None and self._selected.count() >= self._max_count:
            return
        self._available.takeItem(self._available.row(item))
        self._selected.addItem(item)
        self._selected.setCurrentItem(item)
        self._refresh_hints()

    def _remove_current(self) -> None:
        item = self._selected.currentItem()
        if item is None:
            return
        self._selected.takeItem(self._selected.row(item))
        self._available.addItem(item)
        self._available.setCurrentItem(item)
        self._refresh_hints()

    def _move(self, delta: int) -> None:
        row = self._selected.currentRow()
        if row < 0:
            return
        target = row + delta
        if not 0 <= target < self._selected.count():
            return
        item = self._selected.takeItem(row)
        self._selected.insertItem(target, item)
        self._selected.setCurrentRow(target)

    def _reset_default(self) -> None:
        self._selected.clear()
        self._available.clear()
        for device in self._devices.values():
            self._available.addItem(self._make_item(device))
        self._refresh_hints()

    # ==================================================================
    # 结果
    # ==================================================================
    def selected_ids(self) -> list[str]:
        ids: list[str] = []
        for row in range(self._selected.count()):
            item = self._selected.item(row)
            dev_id = item.data(DEV_ID_ROLE)
            if isinstance(dev_id, str):
                ids.append(dev_id)
        return ids
