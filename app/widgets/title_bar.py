"""主窗口标题栏内容（放进 FluentQt Window 的系统标题栏区域）。

窗口外壳改用 FluentQt 的 ``Window``：拖动、最小化/最大化/关闭按钮、圆角与
Mica 背景都由它提供，这里只负责应用自己的内容——品牌标记、标题/副标题、
主题切换与设置入口。
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from ..theme import theme
from .glyph_icons import make_icon

try:  # FluentQt 是可选依赖（旧环境里没有时退回普通按钮）
    import fluentqt
except Exception:  # noqa: BLE001
    fluentqt = None  # type: ignore[assignment]


class _Logo(QWidget):
    """品牌标记：圆角方块 + 强调色。"""

    def __init__(self, size: int = 22, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._size = size
        self.setFixedSize(size, size)

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = theme().palette
        rect = self.rect().adjusted(0, 0, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(
            float(rect.x()), float(rect.y()), float(rect.width()), float(rect.height()), 6, 6
        )
        painter.fillPath(path, QColor(palette.accent))
        painter.setPen(QColor(palette.on_accent))
        font = QFont(self.font())
        font.setPointSizeF(self._size * 0.44)
        font.setWeight(QFont.Bold)
        painter.setFont(font)
        painter.drawText(rect, Qt.AlignCenter, "H")
        painter.end()


class TitleBar(QWidget):
    """Fluent 标题栏里的应用内容区。"""

    minimize_requested = Signal()
    maximize_requested = Signal()
    close_requested = Signal()
    theme_toggle_requested = Signal()
    settings_requested = Signal()

    def __init__(
        self, parent: QWidget, title: str = "华为智慧生活", subtitle: str = "PC 控制台"
    ) -> None:
        super().__init__(parent)
        self.setObjectName("AppTitleBar")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._icon_targets: list[tuple[object, str]] = []
        self._build(title, subtitle)
        self.refresh_icons()

    def _build(self, title: str, subtitle: str) -> None:
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 8, 0)
        layout.setSpacing(8)

        layout.addWidget(_Logo(20), 0, Qt.AlignVCenter)

        self._title = QLabel(title)
        self._title.setStyleSheet("font-size: 13px; font-weight: 600; background: transparent;")
        layout.addWidget(self._title, 0, Qt.AlignVCenter)
        self._subtitle = QLabel(subtitle)
        self._subtitle.setObjectName("AppSubTitle")
        self._subtitle.setStyleSheet("font-size: 12px; background: transparent;")
        layout.addWidget(self._subtitle, 0, Qt.AlignVCenter)
        layout.addStretch(1)

        self._theme_btn = self._icon_button("moon", "切换深色 / 浅色主题")
        self._theme_btn.clicked.connect(self.theme_toggle_requested.emit)
        layout.addWidget(self._theme_btn, 0, Qt.AlignVCenter)

        self._settings_btn = self._icon_button("settings", "设置")
        self._settings_btn.clicked.connect(self.settings_requested.emit)
        layout.addWidget(self._settings_btn, 0, Qt.AlignVCenter)

    def _icon_button(self, name: str, tooltip: str):
        if fluentqt is not None:
            button = fluentqt.Button(self)
            button.setFluentStyle(fluentqt.Button.ButtonStyle.Subtle)
        else:  # pragma: no cover - 旧环境兜底
            from PySide6.QtWidgets import QPushButton

            button = QPushButton(self)
            button.setFlat(True)
        button.setToolTip(tooltip)
        button.setFixedSize(32, 28)
        button.setIconSize(QSize(16, 16))
        button.setCursor(Qt.PointingHandCursor)
        self._icon_targets.append((button, name))
        return button

    # ---------- 图标 ----------
    def refresh_icons(self) -> None:
        palette = theme().palette
        self._title.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {palette.text}; background: transparent;"
        )
        self._subtitle.setStyleSheet(
            f"font-size: 12px; color: {palette.text_3}; background: transparent;"
        )
        for button, name in self._icon_targets:
            button.setIcon(make_icon(name, palette.text_2, 16, width=1.4))

    def _set_icon(self, button, name: str) -> None:
        for index, (target, _old) in enumerate(self._icon_targets):
            if target is button:
                self._icon_targets[index] = (button, name)
                break
        button.setIcon(make_icon(name, theme().palette.text_2, 16, width=1.4))

    # ---------- 状态 ----------
    def set_theme_icon(self, dark: bool) -> None:
        self._set_icon(self._theme_btn, "sun" if dark else "moon")
        self._theme_btn.setToolTip("切换到浅色主题" if dark else "切换到深色主题")

    def set_maximized(self, maximized: bool) -> None:
        value = "true" if maximized else "false"
        self.setProperty("winMaximized", value)
        self._settings_btn.setVisible(True)

    def set_subtitle(self, text: str) -> None:
        self._subtitle.setText(text)

    def set_controls_visible(self, visible: bool) -> None:
        """保留接口：主题切换与设置入口始终可见。"""
        self._theme_btn.setVisible(True)
        self._settings_btn.setVisible(True)
