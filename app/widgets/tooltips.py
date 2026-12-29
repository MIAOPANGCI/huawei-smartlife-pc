"""把系统提示框（QToolTip）统一成当前主题的样式。

为什么不能只靠全局 QSS 的 ``QToolTip`` 规则：QTipLabel 会继承触发它的
控件（FluentQt 的按钮 / 输入框）的调色板，那里 ``Window`` 是纯黑，在
Windows 上会把 ``QToolTip`` 规则覆盖掉，提示框就成了一块黑底方框。

这里装一个应用级事件过滤器，在 QTipLabel 显示前把主题样式直接写到它
自己身上：背景、文字、描边、圆角、内边距都跟随当前深浅与主题色。
每次显示都重新写，切换主题后不用重建过滤器也能立刻生效。
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication

from ..theme import theme


def tooltip_qss() -> str:
    """当前主题下的提示框样式表。"""
    pal = theme().palette
    return (
        f"background: {pal.surface_3};"
        f" color: {pal.text};"
        f" border: 1px solid {pal.border};"
        " border-radius: 6px;"
        " padding: 6px 9px;"
    )


class _TooltipStyler(QObject):
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() == QEvent.Type.Show and obj.metaObject().className() == "QTipLabel":
            try:
                obj.setStyleSheet(tooltip_qss())  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - 提示框样式失败不影响交互
                pass
        return False


def install_tooltip_theme(app: QApplication | None = None) -> None:
    """装一次即可；重复调用不会叠加过滤器。"""
    app = app or QApplication.instance()
    if app is None or getattr(app, "_tooltip_styler_installed", False):
        return
    styler = _TooltipStyler(app)
    app.installEventFilter(styler)
    app._tooltip_styler_installed = True  # type: ignore[attr-defined]
    app._tooltip_styler = styler  # type: ignore[attr-defined]  # 防被回收
