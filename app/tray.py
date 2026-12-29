"""系统托盘：图标、右键菜单、左键弹出设备面板。

托盘在部分环境（无桌面会话、远程终端）不可用，``available`` 为 False 时
调用方会跳过「关闭到托盘」等逻辑，不影响主程序。

右键菜单的条目可以由设置里「托盘菜单」自选：``TRAY_MENU_ITEMS`` 是全部可选
条目，``DEFAULT_TRAY_MENU_ITEMS`` 是默认显示的常用几条（精简过的默认，不把
磁贴调试项全堆出来）。「退出」永远显示，不在可隐藏列表里。
"""

from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

# (key, 菜单文字) —— 顺序就是右键菜单里的顺序
TRAY_MENU_ITEMS: tuple[tuple[str, str], ...] = (
    ("open_main", "打开主界面"),
    ("open_panel", "托盘面板"),
    ("open_board", "桌面挂件"),
    ("open_tiles", "桌面磁贴"),
    ("tiles_settings", "磁贴设置…"),
    ("tile_locked", "锁定磁贴位置"),
    ("tile_click_through", "磁贴点击穿透"),
    ("open_wall", "多路同屏"),
)

# 默认只留最常用的几项；磁贴设置 / 锁定 / 穿透默认收起，需要时在设置里打开
DEFAULT_TRAY_MENU_ITEMS: tuple[str, ...] = (
    "open_main",
    "open_panel",
    "open_board",
    "open_tiles",
    "open_wall",
)

_KNOWN_KEYS = {key for key, _label in TRAY_MENU_ITEMS}


def sanitize_tray_menu_items(keys) -> list[str]:
    """过滤未知 key、去重，并按菜单的固定顺序返回。"""
    if keys is None:
        keys = DEFAULT_TRAY_MENU_ITEMS
    if isinstance(keys, str):
        keys = [keys]
    try:
        wanted = {str(key) for key in keys}
    except TypeError:
        wanted = set(DEFAULT_TRAY_MENU_ITEMS)
    wanted &= _KNOWN_KEYS
    return [key for key, _label in TRAY_MENU_ITEMS if key in wanted]


class TrayController(QObject):
    """封装 QSystemTrayIcon，把交互转成信号。"""

    open_panel = Signal()
    open_main = Signal()
    open_board = Signal()
    open_tiles = Signal()
    tiles_settings = Signal()
    tile_locked = Signal(bool)
    tile_click_through = Signal(bool)
    open_wall = Signal()
    quit_requested = Signal()

    def __init__(
        self,
        icon: QIcon,
        parent: QObject | None = None,
        *,
        menu_items: list[str] | None = None,
        tile_locked: bool = False,
        tile_click_through: bool = False,
    ) -> None:
        super().__init__(parent)
        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip("华为智慧生活 · PC 控制台")
        self._items = sanitize_tray_menu_items(menu_items)
        # 磁贴状态的「真实值」自己记着：菜单可能没显示那两个勾选项，
        # 但状态仍要被 set_tile_locked / set_tile_click_through 同步
        self._locked = bool(tile_locked)
        self._through = bool(tile_click_through)
        self._lock_action = None
        self._through_action = None
        self._menu: QMenu | None = None
        self._build_menu()

        self._tray.activated.connect(self._on_activated)

    # ---------- 菜单 ----------
    def _build_menu(self) -> None:
        old = self._menu
        menu = QMenu()
        self._lock_action = None
        self._through_action = None
        for key in self._items:
            if key == "tile_locked":
                action = menu.addAction("锁定磁贴位置")
                action.setCheckable(True)
                action.setChecked(self._locked)
                action.toggled.connect(self._on_lock_toggled)
                self._lock_action = action
            elif key == "tile_click_through":
                action = menu.addAction("磁贴点击穿透")
                action.setCheckable(True)
                action.setChecked(self._through)
                action.toggled.connect(self._on_through_toggled)
                self._through_action = action
            else:
                label = next(text for k, text in TRAY_MENU_ITEMS if k == key)
                menu.addAction(label, self._slot_for(key))
        if menu.actions():
            menu.addSeparator()
        menu.addAction("退出", self.quit_requested.emit)
        self._menu = menu
        self._tray.setContextMenu(menu)
        if old is not None:
            old.deleteLater()

    def _slot_for(self, key: str):
        return {
            "open_main": self.open_main.emit,
            "open_panel": self.open_panel.emit,
            "open_board": self.open_board.emit,
            "open_tiles": self.open_tiles.emit,
            "tiles_settings": self.tiles_settings.emit,
            "open_wall": self.open_wall.emit,
        }.get(key, lambda: None)

    def _on_lock_toggled(self, checked: bool) -> None:
        self._locked = bool(checked)
        self.tile_locked.emit(self._locked)

    def _on_through_toggled(self, checked: bool) -> None:
        self._through = bool(checked)
        self.tile_click_through.emit(self._through)

    @property
    def menu_items(self) -> list[str]:
        return list(self._items)

    def set_menu_items(self, keys) -> None:
        """按新的条目列表重建右键菜单（设置里改完立即生效）。"""
        cleaned = sanitize_tray_menu_items(keys)
        if cleaned == self._items:
            return
        self._items = cleaned
        self._build_menu()

    def menu_action_texts(self) -> list[str]:
        """当前右键菜单里可见条目的文字（自检 / 调试用）。"""
        if self._menu is None:
            return []
        return [action.text() for action in self._menu.actions() if not action.isSeparator()]

    # ---------- 生命周期 ----------
    def set_icon(self, icon: QIcon) -> None:
        """换托盘图标（换主题色时同步，不用重建托盘）。"""
        self._tray.setIcon(icon)

    @property
    def icon(self) -> QIcon:
        return self._tray.icon()

    @property
    def available(self) -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def show(self) -> None:
        if self.available:
            self._tray.show()

    def hide(self) -> None:
        self._tray.hide()

    def show_message(self, title: str, message: str) -> None:
        if self.available:
            self._tray.showMessage(title, message, QSystemTrayIcon.Information, 3000)

    # ---------- 磁贴开关状态 ----------
    def set_tile_locked(self, locked: bool) -> None:
        """同步菜单勾选（blockSignals：同步状态不该反过来再触发一次保存）。"""
        self._locked = bool(locked)
        action = self._lock_action
        if action is None:
            return
        action.blockSignals(True)
        action.setChecked(self._locked)
        action.blockSignals(False)

    def set_tile_click_through(self, enabled: bool) -> None:
        self._through = bool(enabled)
        action = self._through_action
        if action is None:
            return
        action.blockSignals(True)
        action.setChecked(self._through)
        action.blockSignals(False)

    # ---------- 交互 ----------
    def _on_activated(self, reason) -> None:  # noqa: ANN001 - Qt 枚举
        if reason in (
            QSystemTrayIcon.Trigger,
            QSystemTrayIcon.DoubleClick,
            QSystemTrayIcon.MiddleClick,
        ):
            self.open_panel.emit()
