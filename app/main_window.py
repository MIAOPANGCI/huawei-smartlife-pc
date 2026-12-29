"""主窗口：无边框外壳 + 页面切换 + 信号编排。

这里是把「控制器（业务）」与「页面（显示）」连起来的唯一地方：
控制器发信号 → 主窗口更新 UI；UI 发信号 → 主窗口调用控制器。
页面之间不互相引用，便于单独替换或测试。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import fluentqt
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QApplication,
    QMessageBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from .camera_popup import CameraPopup
from .controller import APP_DIR, UI_SETTINGS_PATH, AppController, friendly_error
from . import device_spec
from . import audio as audio_module
from . import autostart
from . import updater
from .dialogs.camera_dialog import CameraDialog
from .dialogs.camera_wall import CameraWall
from .dialogs.device_dialog import DeviceDialog
from .dialogs.device_picker import DevicePickerDialog
from .dialogs.settings_dialog import SettingsDialog
from .tray import TrayController, sanitize_tray_menu_items
from .tray_panel import TrayPanel
from .widget_board import WidgetBoard
from .widget_tile import DEFAULT_OPACITY, MAX_TILES, TileBoard
from .widgets.glyph_icons import make_app_icon
from .widgets.tooltips import install_tooltip_theme
from .pages.dashboard_page import DashboardPage
from .pages.login_page import LoginPage
from .theme import apply_font, build_qss, theme
from .widgets import motion
from .widgets.fluent_chrome import (
    WindowBackdrop,
    apply_window_material,
    install_titlebar_backdrop,
    normalize_material,
    normalize_strength,
    refresh_material_windows,
)
from .widgets.title_bar import TitleBar
from .widgets.toast import ToastHost
from .workers import run_async

_LOGGER = logging.getLogger(__name__)


class MainWindow(fluentqt.Window):
    """应用主窗口（FluentQt Window：原生圆角、Mica 背景、系统标题栏按钮）。"""

    def __init__(self, controller: AppController, *, start_hidden: bool = False) -> None:
        super().__init__()
        install_tooltip_theme()
        self.controller = controller
        # 开机自启动以 --tray 启动时窗口默认不显示，靠托盘唤起；
        # 但万一没有可恢复的会话，还是得把窗口放出来（见 _bootstrap）
        self._start_hidden = bool(start_hidden)
        self._device_dialog: DeviceDialog | None = None
        # 每台摄像头一个独立窗口：客厅和门口可以同时看，不互相顶掉
        self._camera_dialogs: dict[str, CameraDialog] = {}
        # 多路同屏（单实例；关掉再开会重建）
        self._camera_wall: CameraWall | None = None
        # 挂件旁的快捷画面浮层（懒加载，关闭后保留实例，下次直接重连）
        self._camera_popup: CameraPopup | None = None
        self._settings: dict = self._load_settings()
        self._startup_pending = False
        self._quit_requested = False
        self._board_restored = False      # 启动时只恢复一次挂件
        self._tiles_restored = False      # 磁贴同理

        self.setWindowTitle("华为智慧生活")
        # Fluent 窗口：自绘标题栏 + 圆角 + Mica 背景；标题栏内容在 _build 里注入
        self.setCustomWindowChromeEnabled(True)
        try:
            self.setChromeInteractive(True)
        except Exception:  # noqa: BLE001
            pass
        try:
            # Solid 纯色背景：Mica 会把桌面壁纸的深蓝/杂色透进来，
            # 和卡片的中性灰对不上，整体显脏、显黑
            self.setBackdropEffect(fluentqt.BackdropEffect.Solid)
        except Exception:  # noqa: BLE001
            pass
        self.setMinimumSize(1080, 700)
        self.resize(1280, 800)

        self._build()
        self._init_widgets()
        self._connect_controller()
        self._apply_theme()
        self._apply_window_material()

        # 协议调试订阅默认关闭；注入一次，之后由设置对话框切换。
        # 放在信号连接之后，那条「已开启」提示才有人显示。
        # reconnect=False：此刻还没连实时通道，等登录后连接时自然带上。
        self.controller.set_capture_enabled(
            bool(self._settings.get("capture_telemetry")), reconnect=False
        )
        self.controller.set_raw_protocol(bool(self._settings.get("raw_protocol")))
        # 界面动画总开关，必须在任何过渡发生之前注入
        motion.set_enabled(bool(self._settings.get("motion", True)))

        # 启动后异步尝试恢复会话，避免卡住首屏
        QTimer.singleShot(120, self._bootstrap)

    # ==================================================================
    # 构建
    # ==================================================================
    def centralWidget(self):  # 兼容旧接口 / 自检
        return getattr(self, "_root", None)

    def _build(self) -> None:
        # 内容区自己画不透明主题底色：Fluent Window 失活时会把透明底提亮一档，
        # 点开设备详情整窗跟着泛白（见 widgets/fluent_chrome.py 的说明）
        root = WindowBackdrop()
        self._backdrop_widget = root
        layout = QVBoxLayout(root)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._stack = QStackedWidget()
        self.login_page = LoginPage()
        self.dashboard = DashboardPage(self.controller.store)
        self._stack.addWidget(self.login_page)
        self._stack.addWidget(self.dashboard)
        layout.addWidget(self._stack, 1)

        self._root = root
        self.setContentWidget(root)

        # 应用标题栏内容放进 Fluent 窗口自带的标题栏区域
        self.title_bar = TitleBar(self.titleBar())
        self.title_bar.minimize_requested.connect(self.showMinimized)
        self.title_bar.maximize_requested.connect(self._toggle_maximize)
        self.title_bar.close_requested.connect(self.close)
        self.title_bar.theme_toggle_requested.connect(self._toggle_theme)
        self.title_bar.settings_requested.connect(self._open_settings)
        try:
            self.titleBar().setContentWidget(self.title_bar)
            self.titleBar().refreshChromeExclusions()
        except Exception:  # noqa: BLE001 - 个别平台没有标题栏内容区
            pass
        self._chrome_backdrop = install_titlebar_backdrop(self)

        self.toast = ToastHost(root)

        # 登录页交互
        self.login_page.login_requested.connect(self._on_login_requested)
        self.login_page.code_submitted.connect(self.controller.submit_challenge)
        self.login_page.channel_requested.connect(self.controller.select_challenge_channel)
        self.login_page.channel_switched.connect(self.controller.switch_challenge_channel)

        # 看板交互
        self.dashboard.refresh_requested.connect(self.controller.refresh)
        self.dashboard.mqtt_toggle_requested.connect(self._toggle_mqtt)
        self.dashboard.device_open_requested.connect(self._open_device)
        self.dashboard.device_power_requested.connect(self._on_power_requested)
        self.dashboard.settings_requested.connect(self._open_settings)
        self.dashboard.manual_camera_requested.connect(self._open_manual_camera)
        self.dashboard.scenes_requested.connect(self.controller.load_scenes)
        self.dashboard.scene_execute_requested.connect(self.controller.execute_scene)
        self.dashboard.logout_requested.connect(self._confirm_logout)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().resizeEvent(event)
        if hasattr(self, "toast"):
            self.toast._reposition()
        dialog = getattr(self, "_device_dialog", None)
        if dialog is not None and dialog.isVisible():
            if hasattr(dialog, "_keep_inside_parent"):
                dialog._keep_inside_parent()

    # ==================================================================
    # 托盘 / 托盘面板 / 桌面挂件
    # ==================================================================
    def _init_widgets(self) -> None:
        tray_layout = self._settings.get("tray_layout", "grid")
        board_state = self._settings.get("board", {})
        if not isinstance(board_state, dict):
            board_state = {}

        self.tray = TrayController(
            make_app_icon(theme().accent_color),
            self,
            menu_items=self._tray_menu_items(),
            tile_locked=bool(self._settings.get("tiles_locked", False)),
            tile_click_through=bool(self._settings.get("tiles_click_through", False)),
        )
        # 面板与挂件都是独立顶层窗口（parent=None，见各自构造函数的说明），
        # 由主窗口持有引用，避免主窗口最小化时被连带隐藏。
        self.tray_panel = TrayPanel(tray_layout)
        self.board = WidgetBoard(board_state)
        # 桌面磁贴：每台设备一块独立小窗，和挂件并存、各有各的开关。
        # 位置按 dev_id 存，换设备顺序不会串位。
        self.tile_board = TileBoard(
            self._settings.get("tiles_positions"), **self._tile_options()
        )
        self.tile_board.on_power = self._on_power_requested
        self.tile_board.on_command = self._on_tile_command
        self.tile_board.on_detail = self._open_device
        self.tile_board.on_state_changed = self._on_tiles_state_changed
        self.tile_board.on_dismissed = self._on_tile_dismissed
        self.tile_board.on_settings = self._edit_tiles_devices
        self.tile_board.on_locked = self._set_tile_locked
        self.tile_board.on_click_through = self._set_tile_click_through

        self.tray.open_panel.connect(self._show_tray_panel)
        self.tray.open_main.connect(self._show_main_window)
        self.tray.open_board.connect(self._show_board)
        self.tray.open_tiles.connect(self._show_tiles)
        self.tray.tiles_settings.connect(self._edit_tiles_devices)
        self.tray.tile_locked.connect(self._set_tile_locked)
        self.tray.tile_click_through.connect(self._set_tile_click_through)
        self.tray.open_wall.connect(self._open_camera_wall)
        self.tray.quit_requested.connect(self._quit_app)

        self.tray_panel.power_requested.connect(self._on_power_requested)
        self.tray_panel.open_main.connect(self._show_main_window)
        self.tray_panel.layout_changed.connect(self._on_tray_layout_changed)
        self.tray_panel.devices_edit_requested.connect(self._edit_tray_devices)

        self.board.power_requested.connect(self._on_power_requested)
        self.board.state_changed.connect(self._on_board_state_changed)
        self.board.devices_edit_requested.connect(self._edit_board_devices)
        self.board.camera_requested.connect(self._toggle_camera_popup)
        self.board.board_hidden.connect(self._on_board_hidden)
        self.board.dismissed.connect(lambda: self._remember_board_visible(False))

        self.tray.show()
        # 托盘菜单里的两个勾选要跟已存设置一致（否则点了会先"反向"一次）
        self.tray.set_tile_locked(bool(self._settings.get("tiles_locked", False)))
        self.tray.set_tile_click_through(
            bool(self._settings.get("tiles_click_through", False))
        )

    # ---- 设备顺序：自选优先，未自选时按「在线优先 + 名称」自动排 ----
    def _default_order(self, require_switch: bool) -> list:
        devices = [
            device
            for device in self.controller.store.all()
            if not require_switch or device_spec.find_switch_service(device) is not None
        ]
        devices.sort(key=lambda d: (d.online is not True, d.name or ""))
        return devices

    def _ordered_devices(
        self, setting_key: str, require_switch: bool = False
    ) -> list:
        """按用户自选的 id 顺序取设备；列表为空则用默认规则。

        自选语义是"只显示我挑的这几个"，所以快照里新增的设备不会自动插进来，
        需要用户自己去选择对话框里加。
        """
        stored = self._settings.get(setting_key)
        if not isinstance(stored, list) or not stored:
            return self._default_order(require_switch)

        store = self.controller.store
        result = []
        for dev_id in stored:
            if not isinstance(dev_id, str):
                continue
            device = store.get(dev_id)
            if device is None:
                continue    # 设备已被删除 / 移出家庭
            if require_switch and device_spec.find_switch_service(device) is None:
                continue    # 后来失去开关能力的设备不硬塞进挂件
            result.append(device)
        return result or self._default_order(require_switch)

    def _sync_tray_devices(self) -> None:
        self.tray_panel.set_devices(self._ordered_devices("tray_devices"))

    def _sync_board_devices(self) -> None:
        self.board.set_devices(self._ordered_devices("board_devices", require_switch=True))
        # 磁贴只放有开关能力的设备：没有开关的摆一块"点不动的方块"没意义
        self.tile_board.set_devices(
            self._ordered_devices("tiles_devices", require_switch=True)
        )
        # 相机按钮跟着摄像头数量走：一台都没有就藏起来，不制造点开只会报错的入口
        self.board.set_camera_available(bool(self._camera_targets()))
        if self._camera_popup is not None and self._camera_popup.isVisible():
            self._camera_popup.set_targets(self._camera_targets())

    # ---------- 挂件旁的快捷实时画面 ----------
    def _camera_targets(self) -> list[dict]:
        """挂件浮层能看的摄像头，已填地址的排前面。

        没填地址的也带上：设备在，用户点开就是「去配置」的引导，
        比在挂件上找不到入口强。但已配置的必须排前面，否则每次点开
        先是空白引导，看画面还要再切一次。
        """
        from huawei_smartlife.camera import filter_cameras

        targets: list[dict] = [
            {
                "key": device.dev_id,
                "name": device.name or "摄像头",
                "config": self._camera_config(device.dev_id),
            }
            for device in filter_cameras(self.controller.store.all())
        ]

        # 手动添加的那台不属于华为账号，但一样能看，配置存在 cameras["manual"]
        manual = self._camera_config("manual")
        if str(manual.get("host") or "").strip():
            targets.append(
                {"key": "manual", "name": "网络摄像头", "config": manual}
            )

        targets.sort(
            key=lambda item: (
                not str(item["config"].get("host") or "").strip(),  # 已配置的在前
                item["key"] == "manual",                           # 华为设备优先于手动接入
                item["name"],
            )
        )
        return targets

    def _toggle_camera_popup(self) -> None:
        popup = self._camera_popup
        if popup is not None and popup.isVisible():
            popup.hide()
            return

        targets = self._camera_targets()
        if not targets:
            self.toast.show_toast(
                "还没有摄像头：可在主界面点相机图标手动接入", "info"
            )
            return

        if popup is None:
            popup = CameraPopup()
            popup.configure_requested.connect(self._on_camera_popup_configure)
            popup.target_changed.connect(self._remember_camera)
            popup.closed.connect(self._on_camera_popup_closed)
            self._camera_popup = popup

        # 上次看的那台：不靠名字排序去猜，猜不准
        popup.set_targets(targets, preferred=self._camera_last_key())
        # 贴着挂件弹，挂件常贴右边，所以浮层会落在它左侧
        popup.show_for(self.board.frameGeometry())
        self.board.set_edge_hide_paused(True)

    def _camera_last_key(self) -> str:
        """挂件相机按钮默认看哪台。

        设置里点明了就固定那台（"跟随上次查看"为空串时走记忆）。拿名字或
        排序去猜"用户大概想看哪台"是猜不准的，所以给了明确选择。
        """
        fixed = str(self._settings.get("camera_default") or "")
        if fixed:
            return fixed
        return str(self._settings.get("board_camera") or "")

    def _remember_camera(self, key: str) -> None:
        if not key or self._settings.get("board_camera") == key:
            return
        self._settings["board_camera"] = key
        self._save_settings()

    def _set_camera_default(self, key: str) -> None:
        """设置里的「相机按钮默认看」：空串表示跟随上次查看。"""
        self._settings["camera_default"] = key
        self._save_settings()
        if not key:
            self.toast.show_toast("相机按钮将跟随上次查看的那台", "info")
            return
        name = next(
            (item["name"] for item in self._camera_targets() if str(item["key"]) == key),
            "该摄像头",
        )
        self.toast.show_toast(f"相机按钮默认打开：{name}", "info")

    def _set_audio_volume(self, value: float) -> None:
        """设置里的「默认音量」：下次启动的初始音量，顺便应用到开着的画面。"""
        value = max(0.0, min(audio_module.MAX_VOLUME, float(value)))
        self._settings["audio_volume"] = round(value, 3)
        self._save_settings()
        # 记成"本次运行的音量"，之后新开的画面窗直接沿用
        audio_module.remember_volume(value)
        # 已经开着的窗口也跟上——不然改完设置看不到任何变化，会以为没生效
        for dialog in self._camera_dialogs.values():
            dialog.set_audio_volume(value)
        if self._camera_wall is not None:
            self._camera_wall.set_audio_volume(value)
        if self._camera_popup is not None:
            self._camera_popup.set_audio_volume(value)

    def _set_autostart(self, dialog: SettingsDialog, enabled: bool) -> None:
        """开机自启动：写 HKCU 的 Run 键。

        只认注册表，不往 ui_settings.json 里再存一份——两处真相迟早会对不上
        （用户可能在任务管理器里直接禁掉了启动项）。
        """
        try:
            if enabled:
                autostart.enable()
            else:
                autostart.disable()
        except OSError as error:
            # 杀毒软件拦截 / 注册表权限异常：把勾选框改回真实状态，别让界面说谎
            dialog.set_autostart(autostart.is_enabled())
            self.toast.show_toast(f"开机自启动设置失败：{error}", "warning")
            return

        self.toast.show_toast(
            "已设为开机自启动，登录后自动运行到托盘" if enabled else "已取消开机自启动",
            "info",
        )

    def _set_board_restore(self, enabled: bool) -> None:
        """设置里的「启动时恢复上次打开的桌面挂件」。"""
        self._settings["board_restore"] = bool(enabled)
        self._save_settings()
        self.toast.show_toast(
            "启动时将恢复上次打开的挂件"
            if enabled
            else "启动时不再自动打开挂件",
            "info",
        )

    def _on_update_ready(self, new_dir: str) -> None:
        """新版本已下载解压：确认后交给它替换文件，本进程随即退出。

        替换必须由"已经跑在新目录里的那个进程"来做——正在运行的 exe 不能覆盖自己。
        """
        answer = QMessageBox.question(
            self,
            "安装更新",
            "更新包已准备好。\n\n程序会关闭，替换文件后自动重新启动。现在安装吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            updater.launch_updater(Path(new_dir))
        except updater.UpdateError as error:
            QMessageBox.warning(self, "更新失败", str(error))
            return
        self._quit_app()

    def _on_camera_popup_configure(self, key: str) -> None:
        if key == "manual":
            self._open_manual_camera()
        else:
            self._open_camera(key)

    def _on_camera_popup_closed(self) -> None:
        self.board.set_edge_hide_paused(False)

    def _on_board_hidden(self) -> None:
        """挂件收起来了，挂在它身上的画面小窗一并收起。"""
        if self._camera_popup is not None and self._camera_popup.isVisible():
            self._camera_popup.hide()

    def _show_tray_panel(self) -> None:
        from PySide6.QtGui import QCursor

        self._sync_tray_devices()
        self.tray_panel.popup_at(QCursor.pos())

    def _show_main_window(self) -> None:
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()

    def _show_board(self) -> None:
        self._sync_board_devices()
        self.board.show_near()
        self._remember_board_visible(True)

    def _restore_board(self) -> None:
        """启动时按上次的状态恢复挂件。

        只在设备列表加载完之后调一次：挂件要渲染卡片，早于数据只会闪一下空条。
        """
        if self._board_restored:
            return
        self._board_restored = True
        if not bool(self._settings.get("board_restore", True)):
            _LOGGER.info("挂件恢复：设置里已关闭，跳过")
            return
        state = self._settings.get("board")
        if not isinstance(state, dict) or not state.get("visible"):
            _LOGGER.info("挂件恢复：上次是关着的，跳过")
            return
        self._show_board()
        _LOGGER.info(
            "挂件恢复：按上次位置打开 (%s, %s)", state.get("x"), state.get("y")
        )

    # ---- 桌面磁贴 ----
    def _show_tiles(self) -> None:
        """托盘「桌面磁贴」：显示 / 隐藏切换。"""
        self._sync_board_devices()
        if self.tile_board.visible:
            self.tile_board.hide_all()
            self._settings["tiles_visible"] = False
            self._save_settings()
            self.toast.show_toast("已隐藏桌面磁贴", "info")
            return

        if self.tile_board.count == 0:
            self.toast.show_toast("没有可放的设备（磁贴只放有开关能力的设备）", "warning")
            return
        self.tile_board.show_all()
        self._settings["tiles_visible"] = True
        self._save_settings()
        _LOGGER.info("桌面磁贴：已显示 %s 块", self.tile_board.count)

    def _restore_tiles(self) -> None:
        """启动时按上次的状态恢复磁贴（设备加载完之后调一次）。"""
        if self._tiles_restored:
            return
        self._tiles_restored = True
        if not bool(self._settings.get("tiles_visible")):
            return
        self._show_tiles()
        _LOGGER.info("桌面磁贴恢复：%s 块", self.tile_board.count)

    def _tile_options(self) -> dict:
        """磁贴外观选项。键名和 TileBoard.set_options 的参数一致。"""
        return {
            "size_key": str(self._settings.get("tiles_size", "standard")),
            "align": str(self._settings.get("tiles_align", "free")),
            "show_summary": bool(self._settings.get("tiles_summary", True)),
            "wallpaper_mode": bool(self._settings.get("tiles_wallpaper", True)),
            "opacity": float(self._settings.get("tiles_opacity", DEFAULT_OPACITY)),
            "locked": bool(self._settings.get("tiles_locked", False)),
            "click_through": bool(self._settings.get("tiles_click_through", False)),
        }

    def _set_tile_option(self, key: str, value) -> None:
        self._settings[key] = value
        self._save_settings()
        self.tile_board.set_options(**self._tile_options())

    def _set_tile_size(self, value: str) -> None:
        self._set_tile_option("tiles_size", value)

    def _set_tile_align(self, value: str) -> None:
        self._set_tile_option("tiles_align", value)

    def _set_tile_summary(self, value: bool) -> None:
        self._set_tile_option("tiles_summary", bool(value))

    def _set_tile_opacity(self, percent: int) -> None:
        value = max(0.45, min(1.0, int(percent) / 100.0))
        self._settings["tiles_opacity"] = value
        self._save_settings()
        self.tile_board.set_options(opacity=value)

    def _set_font_family(self, family: str) -> None:
        """换字体：立即生效，不用重启。"""
        self._settings["font_family"] = str(family or "")
        self._save_settings()
        apply_font(str(family or ""))
        self._apply_theme()
        self.toast.show_toast(
            f"字体已切换：{family or '系统默认'}", "info"
        )

    def _set_tile_wallpaper(self, value: bool) -> None:
        self._set_tile_option("tiles_wallpaper", bool(value))
        _LOGGER.info("桌面磁贴：壁纸层 %s", "开启" if value else "关闭")

    def _set_tile_locked(self, locked: bool) -> None:
        """锁住磁贴位置（右键菜单和设置里都能改）。"""
        locked = bool(locked)
        if bool(self._settings.get("tiles_locked")) == locked:
            # 右键菜单勾选会回传一次，状态没变就别重复弹提示
            self.tile_board.set_options(locked=locked)
            return
        self._settings["tiles_locked"] = locked
        self._save_settings()
        self.tile_board.set_options(locked=locked)
        self.tray.set_tile_locked(locked)
        _LOGGER.info("桌面磁贴：位置锁定 %s", "开启" if locked else "关闭")
        self.toast.show_toast(
            "磁贴位置已锁定，不会再被拖走" if locked else "磁贴位置已解锁", "info"
        )

    def _set_tile_click_through(self, enabled: bool) -> None:
        """点击穿透：鼠标事件直接落到磁贴下面的桌面/窗口上。"""
        enabled = bool(enabled)
        if bool(self._settings.get("tiles_click_through")) == enabled:
            self.tile_board.set_options(click_through=enabled)
            return
        self._settings["tiles_click_through"] = enabled
        self._save_settings()
        self.tile_board.set_options(click_through=enabled)
        self.tray.set_tile_click_through(enabled)
        _LOGGER.info("桌面磁贴：点击穿透 %s", "开启" if enabled else "关闭")
        self.toast.show_toast(
            "磁贴已开启点击穿透：点磁贴等于点到桌面，"
            "要关掉请到「设置 → 桌面磁贴」或托盘菜单",
            "warning" if enabled else "info",
        )

    # ---- 托盘右键菜单：自选显示哪些条目 ----
    def _tray_menu_items(self) -> list[str]:
        return sanitize_tray_menu_items(self._settings.get("tray_menu_items"))

    def _set_tray_menu_items(self, keys) -> None:
        """改右键菜单：存设置 + 立即重建托盘菜单（不用重启）。"""
        picked = sanitize_tray_menu_items(keys)
        self._settings["tray_menu_items"] = picked
        self._save_settings()
        self.tray.set_menu_items(picked)
        _LOGGER.info("托盘右键菜单：%s", "、".join(picked) or "（仅退出）")

    def _on_tile_command(self, dev_id: str, sid: str, data: dict) -> None:
        """卡片上的加减温度 / 切模式：直接下发，状态等设备回传。"""
        self.controller.send_command(dev_id, sid, data)

    def _edit_tiles_devices(self) -> None:
        """磁贴上放哪几台设备、什么顺序。"""
        self._edit_device_selection(
            "tiles_devices",
            "桌面磁贴 · 自选与排序",
            MAX_TILES,
            require_switch=True,
            on_done=self._sync_board_devices,
        )

    def _on_tiles_state_changed(self, state: dict) -> None:
        self._settings["tiles_positions"] = state
        self._save_settings()

    def _on_tile_dismissed(self, dev_id: str) -> None:
        """右键菜单：隐藏一块（dev_id 为空表示隐藏全部）。"""
        if dev_id:
            self.tile_board.hide_one(dev_id)
            return
        self.tile_board.hide_all()
        self._settings["tiles_visible"] = False
        self._save_settings()
        self.toast.show_toast("已隐藏全部桌面磁贴", "info")

    # ---- 自选设备与排序 ----
    def _edit_tray_devices(self) -> None:
        from .tray_panel import MAX_VISIBLE_DEVICES

        self._edit_device_selection(
            "tray_devices",
            "托盘项目 · 自选与排序",
            MAX_VISIBLE_DEVICES,
            require_switch=False,
            on_done=self._sync_tray_devices,
        )

    def _edit_board_devices(self) -> None:
        from .widget_board import MAX_CARDS

        self._edit_device_selection(
            "board_devices",
            "桌面挂件 · 自选与排序",
            MAX_CARDS,
            require_switch=True,
            on_done=self._sync_board_devices,
        )

    def _edit_device_selection(
        self,
        setting_key: str,
        title: str,
        max_count: int,
        require_switch: bool,
        on_done,
    ) -> None:
        all_devices = [
            device
            for device in self.controller.store.all()
            if not require_switch
            or device_spec.find_switch_service(device) is not None
        ]
        all_devices.sort(key=lambda d: (d.online is not True, d.name or ""))

        current = self._ordered_devices(setting_key, require_switch)
        selected = [device.dev_id for device in current][:max_count]

        # 对话框必须挂一个 parent（主窗口）：无 parent 的 QDialog 在 exec() 返回后
        # 没有任何引用兜底，PySide 析构 C++ 对象的时机和 Qt 内部状态（活动模态窗口 /
        # 焦点）对不上，这就是"点保存后 python has stopped working"的来源。
        # 定位不靠父窗口——exec 前手动搬到屏幕中央，所以主窗口最小化也不影响。
        dialog = DevicePickerDialog(title, all_devices, selected, max_count, self)
        apply_window_material(
            dialog,
            self._current_window_material(),
            self._settings.get("window_material_strength"),
        )
        dialog.adjustSize()
        self._center_dialog_on_screen(dialog)

        accepted = False
        try:
            accepted = dialog.exec() == DevicePickerDialog.Accepted
            picked = dialog.selected_ids() if accepted else []
        finally:
            # 显式交给事件循环销毁：即便 accept 之后还有 pending 的重绘 / 焦点事件，
            # 也不会访问已经析构的对象。
            dialog.hide()
            dialog.deleteLater()

        if not accepted:
            return

        if picked:
            self._settings[setting_key] = picked
            self._save_settings()
            on_done()
            self.toast.show_toast(f"已保存，共 {len(picked)} 个设备", "success")
        else:
            # 一个都不选等价于恢复默认：否则会留下一个空列表，
            # 用户下次打开面板看不到任何设备也不知道怎么改回来。
            self._settings.pop(setting_key, None)
            self._save_settings()
            on_done()
            self.toast.show_toast("已恢复默认排序", "info")

    @staticmethod
    def _center_dialog_on_screen(dialog) -> None:
        """把对话框摆到鼠标所在屏幕的中央（不依赖父窗口位置）。"""
        from PySide6.QtGui import QCursor

        screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        dialog.move(
            area.x() + max(0, (area.width() - dialog.width()) // 2),
            area.y() + max(0, (area.height() - dialog.height()) // 2),
        )

    def _on_tray_layout_changed(self, mode: str) -> None:
        self._settings["tray_layout"] = mode
        self._save_settings()

    def _on_board_state_changed(self, state: dict) -> None:
        # 挂件上报的是位置/锁定/收起；visible 由主窗口自己维护（要区分
        # 用户点 × 关掉和程序退出时隐藏），所以合并时要把它带上
        previous = self._settings.get("board")
        merged = dict(state)
        if isinstance(previous, dict) and "visible" in previous:
            merged["visible"] = previous["visible"]
        self._settings["board"] = merged
        self._save_settings()

    def _remember_board_visible(self, visible: bool) -> None:
        """记住挂件是开着还是被关掉，供下次启动决定要不要自动弹出来。"""
        state = self._settings.get("board")
        state = dict(state) if isinstance(state, dict) else {}
        if state.get("visible") == visible:
            return
        state["visible"] = bool(visible)
        self._settings["board"] = state
        self._save_settings()

    def _quit_app(self) -> None:
        self._quit_requested = True
        self.close()

    # ==================================================================
    # 控制器信号
    # ==================================================================
    def _connect_controller(self) -> None:
        ctrl = self.controller
        ctrl.login_started.connect(lambda: self.login_page.set_busy(True, "登录中…"))
        ctrl.login_succeeded.connect(self._on_login_succeeded)
        ctrl.login_failed.connect(self._on_login_failed)
        ctrl.challenge_required.connect(self.login_page.show_challenge)
        ctrl.logged_out.connect(self._on_logged_out)
        ctrl.snapshot_loaded.connect(self._on_snapshot_loaded)
        ctrl.devices_reloaded.connect(self._on_devices_reloaded)
        ctrl.device_changed.connect(self._on_device_changed)
        ctrl.scenes_loaded.connect(self.dashboard.show_scenes)
        ctrl.mqtt_state_changed.connect(self._on_mqtt_state)
        ctrl.busy_changed.connect(self._on_busy)
        ctrl.log.connect(self.dashboard.append_log)
        ctrl.notify.connect(self.toast.show_toast)

    # ---------- 登录 ----------
    def _on_login_requested(self, account: str, password: str, remember: bool) -> None:
        self._remember = remember
        # 重新点"登录"意味着上一轮挑战作废，把残留的验证码清掉免得误提交
        self.login_page.clear_challenge_input()
        self.controller.login(account, password, remember)

    def _on_login_succeeded(self, account: str) -> None:
        self.login_page.set_busy(False)
        self.login_page.clear_error()
        self._stack.setCurrentWidget(self.dashboard)
        # 登录→主界面跨页幅度最大，给一个稍慢的淡入，
        # 让"进来了"这件事有落点，而不是瞬间换一张脸
        motion.fade_in(self.dashboard, motion.SLOW)
        self.title_bar.set_controls_visible(True)
        self.title_bar.set_subtitle("已登录")
        self.dashboard.set_account(account)
        self.dashboard.set_title("全部设备", "正在加载…")
        self.title_bar.set_controls_visible(True)
        self._startup_pending = True
        self.controller.refresh()
        self.controller.connect_mqtt()

    def _on_login_failed(self, message: str) -> None:
        self.login_page.set_busy(False)
        self.login_page.show_error(message)
        # 验证码提交失败时把焦点放回输入框，省得用户再去点一下
        self.login_page.focus_code()
        # 免密恢复成功了但 token 已失效也会走到这里：隐藏启动时同样得放出来
        self._reveal_if_launched_hidden()

    def _on_logged_out(self, reason: str) -> None:
        self._close_device_dialog()
        self._stack.setCurrentWidget(self.login_page)
        self.login_page.reset()
        self.title_bar.set_subtitle("PC 控制台")
        self.title_bar.set_controls_visible(False)
        self.dashboard.set_mqtt_state(False)
        self.toast.show_toast(reason, "info")

    def _confirm_logout(self) -> None:
        answer = QMessageBox.question(
            self,
            "退出登录",
            "确定要退出登录并删除本地会话吗？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer == QMessageBox.Yes:
            self.controller.logout()

    # ---------- 数据 ----------
    def _on_snapshot_loaded(self, device_count: int, home_count: int) -> None:
        self.dashboard.reload_homes()
        self.dashboard.update_stats(self.controller.mqtt_connected)
        self.dashboard.set_title(
            "全部设备", f"共 {device_count} 个设备 · {home_count} 个家庭"
        )
        account = self.controller.account or ""
        masked = f"{account[:3]}****{account[-4:]}" if len(account) >= 8 else account
        self.title_bar.set_subtitle(masked or "未登录")

        self._sync_tray_devices()
        self._sync_board_devices()
        # 设备就绪后恢复上次的挂件（位置也一并恢复）
        self._restore_board()
        self._restore_tiles()

        # 首次加载完成后应用「启动时默认分类」
        if self._startup_pending:
            self._startup_pending = False
            self.dashboard.show_view(self._settings.get("startup_view", "all"))

    def _on_devices_reloaded(self) -> None:
        # 首屏/刷新拉完设备后让卡片错峰浮出来，比"啪"地铺满一屏更容易看清
        self.dashboard.rebuild_cards(animate=True)
        self.dashboard.reload_homes()
        self.dashboard.update_stats(self.controller.mqtt_connected)
        self._sync_tray_devices()
        self._sync_board_devices()

    def _on_device_changed(self, dev_id: str) -> None:
        self.dashboard.update_device(dev_id)
        device = self.controller.store.get(dev_id)
        if device is not None:
            self.tray_panel.refresh_device(device)
            self.board.refresh_device(device)
            self.tile_board.refresh(device)
        dialog = self._device_dialog
        if dialog is not None and dialog.isVisible() and dialog.dev_id == dev_id:
            device = self.controller.store.get(dev_id)
            if device is not None:
                dialog.reload(device)

    def _on_mqtt_state(self, connected: bool) -> None:
        self.dashboard.set_mqtt_state(connected)
        if connected:
            self.toast.show_toast("实时通道已连接", "success")

    def _on_busy(self, busy: bool, message: str) -> None:
        self.dashboard.set_busy(busy)
        if self._stack.currentWidget() is self.login_page:
            self.login_page.set_busy(busy, message)

    # ---------- 设备 ----------
    def _on_power_requested(self, dev_id: str) -> None:
        device = self.controller.store.get(dev_id)
        if device is None:
            return
        found = device_spec.find_switch_service(device)
        if found is None:
            self.toast.show_toast("该设备没有可用的开关服务", "warning")
            return
        sid, key, value = found
        self.controller.toggle_switch(dev_id, sid, key, value in (1, True))

    def _open_device(self, dev_id: str) -> None:
        device = self.controller.store.get(dev_id)
        if device is None:
            return
        if self._device_dialog is not None:
            if self._device_dialog.dev_id == dev_id and self._device_dialog.isVisible():
                self._device_dialog.raise_()
                self._device_dialog.activateWindow()
                return
            self._device_dialog.close()
            self._device_dialog = None

        host = getattr(self, "_backdrop_widget", None) or self
        dialog = DeviceDialog(
            device,
            host,
            show_advanced=bool(self._settings.get("device_advanced")),
            embedded=True,
        )
        dialog.command_requested.connect(self._on_device_command)
        dialog.query_requested.connect(self.controller.query_service)
        dialog.refresh_requested.connect(self.controller.refresh_device_state)
        dialog.advanced_changed.connect(self._set_device_advanced)
        dialog.camera_requested.connect(self._open_camera)
        dialog.finished.connect(self._on_dialog_finished)
        self._device_dialog = dialog
        dialog.show()
        dialog.raise_()
        self._place_device_dialog(dialog)
        self.controller.refresh_device_state(dev_id)

    def _set_device_advanced(self, enabled: bool) -> None:
        """记住「显示高级信息」的选择。

        设置对话框和详情窗底部都能改这一项，两处共用同一个键；
        详情窗开着的时候要跟着立即生效，否则用户会以为设置没作用。
        """
        self._settings["device_advanced"] = bool(enabled)
        self._save_settings()
        dialog = self._device_dialog
        if dialog is not None and dialog.isVisible():
            dialog.set_show_advanced(bool(enabled))

    def _center_dialog(self, dialog: DeviceDialog) -> None:
        """相对主窗口居中偏右，避免完全遮挡卡片。"""
        geo = self.geometry()
        dialog.move(
            geo.x() + max(0, (geo.width() - dialog.width()) // 2),
            geo.y() + max(0, (geo.height() - dialog.height()) // 2),
        )

    def _place_device_dialog(self, dialog) -> None:
        """把嵌入在主窗口里的详情窗放到内容区正中。"""
        host = dialog.parentWidget()
        if host is None or not getattr(dialog, "_embedded", False):
            return
        x = max(0, (host.width() - dialog.width()) // 2)
        y = max(0, (host.height() - dialog.height()) // 2)
        dialog.move(x, y)

    def _on_dialog_finished(self, _result: int) -> None:
        dialog = self._device_dialog
        self._device_dialog = None
        if dialog is not None and getattr(dialog, "_embedded", False):
            dialog.deleteLater()

    def _on_device_command(self, dev_id: str, sid: str, data: dict, overrides: dict) -> None:
        self.controller.send_command(dev_id, sid, data, **overrides)

    # ---------- 摄像头实时画面 ----------
    def _open_camera(self, dev_id: str) -> None:
        """打开（或聚焦）某台摄像头的实时画面窗口。"""
        # 在主界面看过哪台，挂件的相机按钮就该默认给哪台
        self._remember_camera(dev_id)
        existing = self._camera_dialogs.get(dev_id)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return

        device = self.controller.store.get(dev_id)
        if device is None:
            return

        dialog = CameraDialog(device, self._camera_config(dev_id), self)
        dialog.config_changed.connect(self._save_camera_config)
        dialog.log.connect(self.dashboard.append_log)
        dialog.finished.connect(lambda _result, key=dev_id: self._camera_dialogs.pop(key, None))
        self._camera_dialogs[dev_id] = dialog
        dialog.show()
        self._center_dialog(dialog)

    def _open_camera_wall(self) -> None:
        """多路同屏：一个窗口里同时看几台摄像头。

        和「每台一个窗口」不冲突——那个适合盯一台调参数，这个适合同时扫一眼。
        选中的组合记在 settings 里，下次打开还是这几路。
        """
        targets = self._camera_targets()
        if not targets:
            self.toast.show_toast("还没有可看的摄像头，先在设备里配好地址", "warning")
            return

        existing = self._camera_wall
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return
        if existing is not None:
            # 上次关掉的窗口：先停掉读帧线程再丢掉，别让它挂在后台
            existing.stop_all()
            existing.deleteLater()
            self._camera_wall = None

        stored = self._settings.get("camera_wall")
        selection = [str(key) for key in stored] if isinstance(stored, list) else None
        wall = CameraWall(targets, selection, self)
        wall.selection_changed.connect(self._save_camera_wall_selection)
        self._camera_wall = wall
        wall.show()
        self._center_dialog(wall)

    def _save_camera_wall_selection(self, selection: list) -> None:
        self._settings["camera_wall"] = [str(key) for key in selection]
        self._save_settings()

    def _open_manual_camera(self) -> None:
        """打开「手动添加的网络摄像头」窗口。

        这个入口不查华为设备列表——用来接任何开放 RTSP 的摄像头
        （电信天翼看家、海康、大华，或者同型号但没绑在华为账号上的）。
        配置按固定 key 存在 cameras["manual"] 下，与华为设备的 dev_id 不冲突。
        """
        key = "manual"
        existing = self._camera_dialogs.get(key)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return

        dialog = CameraDialog(
            None,
            self._camera_config(key),
            self,
            manual_name="网络摄像头",
            manual_key=key,
        )
        dialog.config_changed.connect(self._save_camera_config)
        dialog.log.connect(self.dashboard.append_log)
        dialog.finished.connect(
            lambda _result, name=key: self._camera_dialogs.pop(name, None)
        )
        self._camera_dialogs[key] = dialog
        dialog.show()
        self._center_dialog(dialog)

    def _camera_config(self, dev_id: str) -> dict:
        cameras = self._settings.get("cameras")
        if not isinstance(cameras, dict):
            return {}
        entry = cameras.get(dev_id)
        return dict(entry) if isinstance(entry, dict) else {}

    def _save_camera_config(self, dev_id: str, config: dict) -> None:
        """记住这台摄像头的 IP/账号/密码/码流。

        凭据只写在本机 ``ui_settings.json`` 里，不上传、不进日志；
        日志与界面里展示的地址都经过 ``masked_url`` 打码。
        """
        cameras = self._settings.get("cameras")
        if not isinstance(cameras, dict):
            cameras = {}
        cameras[dev_id] = dict(config)
        self._settings["cameras"] = cameras
        self._save_settings()
        # 挂件那边的浮层可能正开着这台：配置改了就按新地址重连，
        # 否则用户改完 IP 还得自己关掉浮层再点开
        if self._camera_popup is not None:
            self._camera_popup.reload_config(dev_id, config)

    def _close_camera_dialogs(self) -> None:
        for dialog in list(self._camera_dialogs.values()):
            dialog.close()
        self._camera_dialogs.clear()
        if self._camera_popup is not None:
            self._camera_popup.hide()

    def _close_device_dialog(self) -> None:
        if self._device_dialog is not None:
            self._device_dialog.close()
            self._device_dialog = None

    # ---------- MQTT ----------
    def _toggle_mqtt(self) -> None:
        if self.controller.mqtt_connected:
            self.controller.disconnect_mqtt()
        else:
            self.controller.connect_mqtt()

    # ==================================================================
    # 主题与设置
    # ==================================================================
    def _apply_app_icon(self) -> None:
        """主题色变化时同步应用 / 任务栏 / 托盘图标。

        应用图标会被 top-level 窗口继承（任务栏按钮、Alt-Tab），托盘单独持有
        一份，所以三处一起换。只换颜色不换形状，未变色时直接跳过，避免无谓重绘。
        """
        accent = theme().accent_color
        if getattr(self, "_icon_accent", None) == accent:
            return
        self._icon_accent = accent
        icon = make_app_icon(accent)
        app = QApplication.instance()
        if app is not None:
            app.setWindowIcon(icon)
        self.setWindowIcon(icon)
        tray = getattr(self, "tray", None)
        if tray is not None:
            tray.set_icon(icon)

    def _apply_theme(self) -> None:
        app = QApplication.instance()
        if app is None:
            return
        # FluentQt 控件自己跟随主题；旧 QSS 只留给还没迁移的自绘/遗留控件，
        # 这里不再整体 setStyleSheet（会把 FluentQt 的排版带偏）
        app.setStyleSheet(build_qss(theme().palette))
        self._apply_app_icon()
        self.title_bar.set_theme_icon(theme().mode == "dark")
        self.title_bar.refresh_icons()
        self.dashboard.apply_theme()
        if hasattr(self, "tray_panel"):
            self.tray_panel.refresh_icons()
            self.board.refresh_icons()
            if self._camera_popup is not None:
                self._camera_popup.refresh_icons()
            # 这些是独立顶层窗口，不在 self.findChildren 里；自绘底板/卡片
            # 必须显式重画，否则切浅色后还留着深色背景
            self._repaint_floating(self.tray_panel)
            self._repaint_floating(self.board)
            self._repaint_floating(self._camera_popup)
            tile_board = getattr(self, "tile_board", None)
            if tile_board is not None:
                tile_board.refresh_theme()
        # 切换深浅后，亚克力/云母的底色色调是按旧主题写入系统的，必须重新套一次，
        # 否则挂件、托盘面板、弹窗的毛玻璃底还留着上一套深浅的色调
        refresh_material_windows()
        self.login_page.apply_theme()
        dialog = getattr(self, "_device_dialog", None)
        if dialog is not None and dialog.isVisible() and hasattr(dialog, "apply_theme"):
            dialog.apply_theme()
        # 自绘控件需要主动重绘（FluentQt 内部某些视图的 update 带参数，容错跳过）
        for widget in self.findChildren(QWidget):
            try:
                widget.update()
            except TypeError:
                pass

    @staticmethod
    def _repaint_floating(window) -> None:
        """重画独立顶层窗口及其子控件（它们不在主窗口的 findChildren 里）。"""
        if window is None:
            return
        try:
            window.update()
        except Exception:  # noqa: BLE001
            pass
        for child in window.findChildren(QWidget):
            try:
                child.update()
            except TypeError:
                pass

    def _toggle_theme(self) -> None:
        mode = theme().toggle_mode()
        self._settings["mode"] = mode
        self._save_settings()
        self._apply_theme()

    def _set_accent(self, name: str) -> None:
        theme().set_accent(name)
        self._settings["accent"] = name
        self._save_settings()
        self._apply_theme()

    def _open_settings(self) -> None:
        families = [
            (home.home_id, home.name)
            for home, _count in self.controller.store.homes_with_counts()
        ]
        dialog = SettingsDialog(
            self.controller.account,
            families,
            self._settings.get("startup_view", "all"),
            capture_enabled=bool(self._settings.get("capture_telemetry")),
            device_advanced=bool(self._settings.get("device_advanced")),
            raw_protocol=bool(self._settings.get("raw_protocol")),
            motion_enabled=bool(self._settings.get("motion", True)),
            cameras=[(item["name"], str(item["key"])) for item in self._camera_targets()],
            camera_default=str(self._settings.get("camera_default") or ""),
            default_volume=float(self._settings.get("audio_volume", 1.0) or 1.0),
            tile_size=str(self._settings.get("tiles_size", "standard")),
            tile_align=str(self._settings.get("tiles_align", "free")),
            tile_show_summary=bool(self._settings.get("tiles_summary", True)),
            tile_wallpaper=bool(self._settings.get("tiles_wallpaper", True)),
            tile_opacity=int(
                round(float(self._settings.get("tiles_opacity", DEFAULT_OPACITY)) * 100)
            ),
            tile_locked=bool(self._settings.get("tiles_locked", False)),
            tile_click_through=bool(self._settings.get("tiles_click_through", False)),
            font_family=str(self._settings.get("font_family", "")),
            board_restore=bool(self._settings.get("board_restore", True)),
            tray_menu_items=self._tray_menu_items(),
            window_material=self._current_window_material(),
            window_material_strength=self._current_material_strength(),
            parent=self,
        )
        dialog.mode_changed.connect(self._set_mode)
        dialog.accent_changed.connect(self._set_accent)
        dialog.motion_changed.connect(self._set_motion)
        dialog.startup_view_changed.connect(self._set_startup_view)
        dialog.capture_changed.connect(self._set_capture)
        dialog.device_advanced_changed.connect(self._set_device_advanced)
        dialog.raw_protocol_changed.connect(self._set_raw_protocol)
        dialog.camera_default_changed.connect(self._set_camera_default)
        dialog.default_volume_changed.connect(self._set_audio_volume)
        dialog.tile_size_changed.connect(self._set_tile_size)
        dialog.tile_align_changed.connect(self._set_tile_align)
        dialog.tile_summary_changed.connect(self._set_tile_summary)
        dialog.tile_wallpaper_changed.connect(self._set_tile_wallpaper)
        dialog.tile_locked_changed.connect(self._set_tile_locked)
        dialog.tile_click_through_changed.connect(self._set_tile_click_through)
        dialog.tile_opacity_changed.connect(self._set_tile_opacity)
        dialog.font_changed.connect(self._set_font_family)
        dialog.board_restore_changed.connect(self._set_board_restore)
        dialog.tray_menu_changed.connect(self._set_tray_menu_items)
        dialog.window_material_changed.connect(self._set_window_material)
        dialog.window_material_strength_changed.connect(self._set_window_material_strength)
        dialog.update_ready.connect(self._on_update_ready)
        dialog.autostart_changed.connect(
            lambda enabled: self._set_autostart(dialog, enabled)
        )
        dialog.logout_requested.connect(self.controller.logout)
        dialog.exec()

    def _set_motion(self, enabled: bool) -> None:
        """界面动画总开关。关掉后所有过渡立即完成（远程桌面/低配机更跟手）。"""
        self._settings["motion"] = bool(enabled)
        self._save_settings()
        motion.set_enabled(bool(enabled))
        self.toast.show_toast(
            "已开启界面动画" if enabled else "已关闭界面动画", "info"
        )

    # ---- 窗口材质：纯色 / 云母 / 亚克力 ----
    def _current_window_material(self) -> str:
        return normalize_material(self._settings.get("window_material"))

    def _current_material_strength(self) -> int:
        return normalize_strength(
            self._settings.get("window_material_strength"),
            self._current_window_material(),
        )

    def _apply_window_material(self) -> None:
        apply_window_material(
            self,
            self._current_window_material(),
            self._settings.get("window_material_strength"),
        )
        # 弹窗 / 托盘面板 / 挂件等浮动窗口一起换材质
        refresh_material_windows()
        if hasattr(self, "dashboard"):
            # 卡片底色跟材质走（云母/亚克力下半透明玻璃底）
            self.dashboard.apply_theme()

    def _set_window_material(self, name: str) -> None:
        material = normalize_material(name)
        self._settings["window_material"] = material
        # 换材质时回到该材质的默认通透度（除非用户随后又拖了滑块）
        self._settings.pop("window_material_strength", None)
        self._save_settings()
        self._apply_window_material()
        _LOGGER.info("窗口材质：%s", material)

    def _set_window_material_strength(self, value: int) -> None:
        material = self._current_window_material()
        self._settings["window_material_strength"] = normalize_strength(value, material)
        self._save_settings()
        self._apply_window_material()

    def _set_raw_protocol(self, enabled: bool) -> None:
        """日志显示原始报文：存盘、通知控制器，并把遥测展开。

        不展开的话，原始报文都记在「遥测」档里，用户开了开关却还是看不到。
        """
        self._settings["raw_protocol"] = bool(enabled)
        self._save_settings()
        self.controller.set_raw_protocol(bool(enabled))
        if enabled:
            self.dashboard.set_log_verbose(True)
        self.toast.show_toast(
            "日志已改为输出原始报文" if enabled else "日志已恢复中文摘要",
            "warning" if enabled else "info",
        )

    def _set_capture(self, enabled: bool) -> None:
        """协议调试开关：存盘并让控制器重连以应用新的订阅范围。"""
        self._settings["capture_telemetry"] = bool(enabled)
        self._save_settings()
        self.controller.set_capture_enabled(bool(enabled))
        if enabled:
            self.toast.show_toast("已开启协议调试订阅，日志会变详细", "warning")
        else:
            self.toast.show_toast("已关闭协议调试订阅", "info")

    def _set_startup_view(self, key: str) -> None:
        """记住「启动时默认打开」的分类，下次登录后自动跳转。"""
        self._settings["startup_view"] = key
        self._save_settings()
        label = {
            "all": "全部设备",
            "scenes": "智能场景",
            "logs": "运行日志",
            "other": "其他设备",
        }.get(key)
        if label is None and key.startswith("home:"):
            label = f"家庭 · {self.controller.store.home_name(key.split(':', 1)[1])}"
        self.toast.show_toast(f"下次启动将打开：{label or '全部设备'}", "info")

    def _set_mode(self, mode: str) -> None:
        theme().set_mode(mode)
        self._settings["mode"] = mode
        self._save_settings()
        self._apply_theme()

    # ==================================================================
    # 设置持久化
    # ==================================================================
    def _load_settings(self) -> dict:
        try:
            with open(UI_SETTINGS_PATH, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_settings(self) -> None:
        try:
            os.makedirs(APP_DIR, exist_ok=True)
            with open(UI_SETTINGS_PATH, "w", encoding="utf-8") as handle:
                json.dump(self._settings, handle, ensure_ascii=False, indent=2)
        except OSError as error:
            _LOGGER.warning("保存界面设置失败: %s", error)

    # ==================================================================
    # 生命周期
    # ==================================================================
    def _bootstrap(self) -> None:
        """启动时尝试免密恢复会话。"""
        self.title_bar.set_controls_visible(False)
        self._remember = True

        def done(restored: bool) -> None:
            if not restored:
                self._stack.setCurrentWidget(self.login_page)
                self.title_bar.set_controls_visible(False)
                if not self.login_page.isVisible():
                    self._stack.setCurrentWidget(self.login_page)
                self._reveal_if_launched_hidden()

        def failed(error: BaseException) -> None:
            self.dashboard.append_log(f"恢复登录状态失败：{friendly_error(error)}", "warning")
            self._stack.setCurrentWidget(self.login_page)
            self._reveal_if_launched_hidden()

        run_async(self.controller.restore_session, done, failed)

    def _reveal_if_launched_hidden(self) -> None:
        """隐藏启动（开机自启）却没恢复出会话时，必须把窗口显示出来。

        否则用户开完机什么也看不到：程序在跑，但停在登录页且窗口是隐藏的，
        桌面上只有托盘图标——没登录过的人根本不知道要去点它登录。
        """
        if self._start_hidden and not self.isVisible():
            self.show()
            self.raise_()

    def _toggle_maximize(self) -> None:
        if self.isMaximized():
            self.showNormal()
            self.title_bar.set_maximized(False)
        else:
            self.showMaximized()
            self.title_bar.set_maximized(True)
        self._sync_window_corners(self.isMaximized())
        if self._device_dialog is not None:
            self._center_dialog(self._device_dialog)

    def _sync_window_corners(self, maximized: bool | None = None) -> None:
        """最大化时去掉圆角，否则屏幕边缘会留出四道缝。

        显式传入状态而不是内部查询：某些平台（如无头/远程会话）里
        ``isMaximized()`` 会慢一拍，导致切完状态后圆角没跟上。
        """
        if maximized is None:
            maximized = self.isMaximized()
        value = "true" if maximized else "false"
        for widget in (self.centralWidget(), self.title_bar):
            if widget is None:
                continue
            # 属性名不能叫 maximized：那是 QWidget 的只读内建属性，写不进去
            widget.setProperty("winMaximized", value)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

    def changeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self._sync_window_corners()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        self._save_settings()
        self._close_device_dialog()
        self._close_camera_dialogs()

        # 托盘可用时，关闭窗口 = 收进托盘（真正退出走托盘菜单）
        if not self._quit_requested and self.tray.available:
            event.ignore()
            self.hide()
            self.tray.show_message(
                "华为智慧生活",
                "已最小化到托盘，右键托盘图标可退出。",
            )
            return

        try:
            self.controller.disconnect_mqtt()
        except Exception:  # noqa: BLE001 - 退出阶段忽略断开异常
            pass
        # 退出前把挂件位置强制落一次盘：平时有 400ms 节流，
        # 拖完立刻关程序的话最后一次位置会被吞掉，下次启动就回到旧位置
        self.board.flush_state()
        self.board.hide()
        # 磁贴是独立顶层窗口，不关掉的话主窗口退出后它们还挂在桌面上
        self.tile_board.close_all()
        if self._camera_wall is not None:
            # 每路一个解码线程，退出前必须停掉，否则进程会拖着不退
            self._camera_wall.stop_all()
        self.tray_panel.hide()
        self.tray.hide()
        super().closeEvent(event)
