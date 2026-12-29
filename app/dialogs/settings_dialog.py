"""设置对话框（Fluent 重做）：Fluent 设置卡片 + 两列。

左列：外观 / 启动 / 更新 / 账号   —— 日常会动的
右列：摄像头 / 桌面挂件 / 桌面磁贴 / 诊断 / 关于 —— 偶尔用到的

外观全部用 FluentQt 的 SettingGroup / SettingCard / Button / ComboBox /
Slider / ToggleSwitch / CheckBox，不再依赖全局 QSS。
"""

from __future__ import annotations

import tempfile
import time
from pathlib import Path

import fluentqt
from PySide6.QtCore import QPoint, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QGuiApplication, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from .. import audio as audio_module
from ..tray import TRAY_MENU_ITEMS, sanitize_tray_menu_items
from ..widgets.fluent_chrome import (
    DEFAULT_STRENGTH,
    MATERIALS,
    adopt_window_material,
    prepare_floating_surface,
    panel_color,
    MAX_STRENGTH,
    normalize_material,
    normalize_strength,
)
from .. import autostart, updater
from ..theme import ACCENT_PRESETS, available_fonts, theme
from ..workers import run_async
from huawei_smartlife.version import VERSION

DIALOG_WIDTH = 900

# 默认音量的下限。不给 0：设成 0 等于"开机就没声音"，用户会以为功能坏了，
# 真想静音在画面里点一下喇叭更直观。
MIN_VOLUME_PERCENT = 30


class _SwitchCheck(QCheckBox):
    """Fluent 开关：为了兼容 QCheckBox 的 isChecked / setChecked 接口，
    继承 QCheckBox 但自绘成 Win11 ToggleSwitch 的外观。"""

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setChecked(checked)
        self.setCursor(Qt.PointingHandCursor)
        self.setFixedSize(44, 24)
        self.setText("")

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pal = theme().palette
        on = self.isChecked()
        rect = QRectF(1, 2, self.width() - 2, self.height() - 4)
        radius = rect.height() / 2
        track = QColor(pal.accent) if on else QColor(pal.surface_3)
        painter.setPen(Qt.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(rect, radius, radius)
        if not on:
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(pal.text_3), 1))
            painter.drawRoundedRect(rect, radius, radius)
        knob = rect.height() - 4
        x = rect.right() - knob - 2 if on else rect.left() + 2
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor("#ffffff") if on else QColor(pal.text_2))
        painter.drawEllipse(QRectF(x, rect.top() + 2, knob, knob))
        painter.end()


class _ColorSwatch(QPushButton):
    """主题色色块（Fluent 圆形色点）。"""

    def __init__(self, name: str, color: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._color = color
        self.setCheckable(True)
        self.setToolTip(name)
        self.setFixedSize(28, 28)
        self.setCursor(Qt.PointingHandCursor)
        self.setFlat(True)

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = QRectF(4, 4, self.width() - 8, self.height() - 8)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(self._color))
        painter.drawEllipse(rect)
        if self.isChecked():
            pal = theme().palette
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(QColor(pal.text), 2))
            painter.drawEllipse(rect.adjusted(1, 1, -1, -1))
        painter.end()


class SettingsDialog(QDialog):
    """Fluent 风格设置对话框。"""

    mode_changed = Signal(str)
    accent_changed = Signal(str)
    motion_changed = Signal(bool)
    startup_view_changed = Signal(str)
    capture_changed = Signal(bool)
    device_advanced_changed = Signal(bool)
    raw_protocol_changed = Signal(bool)
    camera_default_changed = Signal(str)
    default_volume_changed = Signal(float)
    tile_size_changed = Signal(str)
    tile_align_changed = Signal(str)
    tile_summary_changed = Signal(bool)
    tile_wallpaper_changed = Signal(bool)
    tile_locked_changed = Signal(bool)
    tile_click_through_changed = Signal(bool)
    tile_opacity_changed = Signal(int)
    font_changed = Signal(str)
    board_restore_changed = Signal(bool)
    tray_menu_changed = Signal(list)
    window_material_changed = Signal(str)
    window_material_strength_changed = Signal(int)
    autostart_changed = Signal(bool)
    update_ready = Signal(str)
    logout_requested = Signal()

    def __init__(
        self,
        account: str,
        families: list[tuple[str, str]] | None = None,
        startup_view: str = "all",
        capture_enabled: bool = False,
        device_advanced: bool = False,
        raw_protocol: bool = False,
        motion_enabled: bool = True,
        cameras: list[tuple[str, str]] | None = None,
        camera_default: str = "",
        default_volume: float = 1.0,
        tile_size: str = "standard",
        tile_align: str = "free",
        tile_show_summary: bool = True,
        tile_wallpaper: bool = True,
        tile_opacity: int = 55,
        tile_locked: bool = False,
        tile_click_through: bool = False,
        font_family: str = "",
        board_restore: bool = True,
        autostart_enabled: bool | None = None,
        tray_menu_items: list[str] | None = None,
        window_material: str = "solid",
        window_material_strength: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("设置")
        self.setModal(True)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        prepare_floating_surface(self)
        self._drag_offset: QPoint | None = None

        screen = QGuiApplication.primaryScreen()
        limit = int(screen.availableGeometry().width() * 0.92) if screen else DIALOG_WIDTH
        self.setFixedWidth(min(DIALOG_WIDTH, limit))

        self._account = account
        self._families = families or []
        self._startup_view = startup_view
        self._capture_enabled = bool(capture_enabled)
        self._device_advanced = bool(device_advanced)
        self._raw_protocol = bool(raw_protocol)
        self._motion_enabled = bool(motion_enabled)
        self._cameras = cameras or []
        self._camera_default = camera_default
        self._default_volume = max(0.0, min(audio_module.MAX_VOLUME, float(default_volume)))
        self._tile_size = tile_size
        self._tile_align = tile_align
        self._tile_show_summary = bool(tile_show_summary)
        self._tile_wallpaper = bool(tile_wallpaper)
        self._tile_opacity = max(20, min(100, int(tile_opacity)))
        self._tile_locked = bool(tile_locked)
        self._tile_click_through = bool(tile_click_through)
        self._font_family = str(font_family or "")
        self._board_restore = bool(board_restore)
        self._tray_menu_items = sanitize_tray_menu_items(tray_menu_items)
        self._window_material = normalize_material(window_material)
        self._material_strength = normalize_strength(
            window_material_strength, self._window_material
        )
        self._autostart_enabled = (
            autostart.is_enabled() if autostart_enabled is None else bool(autostart_enabled)
        )
        self._update_level = "idle"
        self._hint_labels: list[QLabel] = []
        self._latest: updater.Release | None = None
        self._last_check_at = 0.0
        self._update_busy = False
        self._staged_dir = ""
        self._progress: dict = {"done": 0, "total": 0, "state": "idle"}
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(300)
        self._progress_timer.timeout.connect(self._refresh_progress)
        self._build()

    # ==================================================================
    # 绘制（Fluent 圆角面板）
    # ==================================================================
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = theme().palette
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 8, 8)
        painter.fillPath(path, panel_color(palette.bg_elev))
        painter.setPen(QPen(QColor(palette.border), 1))
        painter.drawPath(path)
        painter.end()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().showEvent(event)
        adopt_window_material(self)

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
        box.setContentsMargins(24, 16, 24, 14)
        box.setSpacing(10)

        head = QHBoxLayout()
        title = fluentqt.Label("设置", shell, fluentTypography=fluentqt.FontRole.BodyLargeStrong)
        title.setStyleSheet(f"font-size: 24px; font-weight: 600; color: {theme().palette.text};")
        self._title_label = title
        head.addWidget(title)
        head.addStretch(1)
        close_top = fluentqt.Button(shell)
        close_top.setFluentStyle(fluentqt.Button.ButtonStyle.Subtle)
        close_top.setText("✕")
        close_top.setFixedSize(34, 30)
        close_top.setToolTip("关闭")
        close_top.setCursor(Qt.PointingHandCursor)
        close_top.clicked.connect(self.accept)
        head.addWidget(close_top)
        box.addLayout(head)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            "QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }"
            "QScrollBar::handle:vertical { background: rgba(255,255,255,0.22); border-radius: 4px; min-height: 24px; }"
            "QScrollBar::add-line, QScrollBar::sub-line { height: 0; }"
        )
        content = QWidget()
        content.setStyleSheet("background: transparent;")
        page = QVBoxLayout(content)
        page.setContentsMargins(0, 0, 6, 0)
        page.setSpacing(12)
        self._scroll.setWidget(content)
        box.addWidget(self._scroll, 1)

        columns = QHBoxLayout()
        columns.setSpacing(18)
        left_host, self._left = self._column()
        right_host, self._right = self._column()
        columns.addWidget(left_host, 1)
        columns.addWidget(right_host, 1)
        page.addLayout(columns)

        self._build_appearance(self._left)
        self._build_startup(self._left)
        self._build_update(self._left)
        self._build_account(self._left)
        self._left.addStretch(1)

        self._build_camera(self._right)
        self._build_board(self._right)
        self._build_tiles(self._right)
        self._build_tray_menu(self._right)
        self._build_diagnosis(self._right)
        self._build_about(self._right)
        self._right.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close = fluentqt.Button("完成", shell)
        close.setFluentStyle(fluentqt.Button.ButtonStyle.Accent)
        close.setMinimumWidth(96)
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        box.addLayout(footer)

        self._fit_to_screen()

    def _column(self) -> tuple[QWidget, QVBoxLayout]:
        host = QWidget()
        host.setStyleSheet("background: transparent;")
        box = QVBoxLayout(host)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(10)
        return host, box

    def _group(self, layout: QVBoxLayout, title: str):
        group = fluentqt.SettingGroup()
        group.setTitle(title)
        layout.addWidget(group)
        return group

    def _row(self, group, title: str, description: str = "", widget: QWidget | None = None):
        card = fluentqt.SettingCard(group)
        try:
            card.setLayoutMode(fluentqt.SettingCard.LayoutMode.Inline)
        except Exception:  # noqa: BLE001
            pass
        card.setTitle(title)
        if description:
            card.setDescription(description)
        if widget is not None:
            card.setActionWidget(widget)
        group.addCard(card)
        return card

    # ---- 外观 ----
    def _build_appearance(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "外观")

        mode_host = QWidget()
        mode_row = QHBoxLayout(mode_host)
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(6)
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        for mode, text in (("dark", "深色"), ("light", "浅色")):
            button = fluentqt.ToggleButton(text, mode_host)
            button.setChecked(theme().mode == mode)
            button.setCursor(Qt.PointingHandCursor)
            button.clicked.connect(
                lambda _c=False, m=mode: (self.mode_changed.emit(m), self.apply_theme())
            )
            self._mode_group.addButton(button)
            mode_row.addWidget(button)
        self._row(group, "主题模式", "深色或浅色界面", mode_host)

        accent_host = QWidget()
        accent_row = QHBoxLayout(accent_host)
        accent_row.setContentsMargins(0, 0, 0, 0)
        accent_row.setSpacing(4)
        self._accent_group = QButtonGroup(self)
        self._accent_group.setExclusive(True)
        for name, color in ACCENT_PRESETS.items():
            swatch = _ColorSwatch(name.strip(), color, accent_host)
            swatch.setChecked(name == theme().accent_name)
            swatch.clicked.connect(
                lambda _c=False, n=name: (self.accent_changed.emit(n), self.apply_theme())
            )
            self._accent_group.addButton(swatch)
            accent_row.addWidget(swatch)
        self._row(group, "主题色", "按钮与高亮使用的强调色", accent_host)

        material_host = QWidget()
        material_row = QHBoxLayout(material_host)
        material_row.setContentsMargins(0, 0, 0, 0)
        material_row.setSpacing(6)
        self._material_group = QButtonGroup(self)
        self._material_group.setExclusive(True)
        self._material_buttons: dict[str, object] = {}
        for key, label in MATERIALS:
            button = fluentqt.ToggleButton(label, material_host)
            button.setChecked(key == self._window_material)
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(
                "纯色：最稳、最省电\n"
                "云母 / 亚克力：透出 Windows 11 的毛玻璃材质（淡入桌面底色）"
            )
            button.clicked.connect(lambda _c=False, k=key: self._on_material_pick(k))
            self._material_group.addButton(button)
            self._material_buttons[key] = button
            material_row.addWidget(button)
        self._row(group, "窗口材质", "毛玻璃材质：云母 / 亚克力", material_host)

        strength_host = QWidget()
        strength_row = QHBoxLayout(strength_host)
        strength_row.setContentsMargins(0, 0, 0, 0)
        strength_row.setSpacing(8)
        self._material_strength_slider = fluentqt.Slider(Qt.Horizontal, strength_host)
        self._material_strength_slider.setRange(0, MAX_STRENGTH)
        self._material_strength_slider.setSingleStep(5)
        self._material_strength_slider.setPageStep(10)
        self._material_strength_slider.setValue(self._material_strength)
        self._material_strength_slider.setFixedWidth(130)
        self._material_strength_slider.setToolTip(
            "底板的通透程度：0% 是纯色，越高越能透出系统毛玻璃材质。\n"
            "调太高时，打开对话框窗口失焦可能会看到亮度轻微变化。"
        )
        self._material_strength_slider.valueChanged.connect(self._on_material_strength)
        strength_row.addWidget(self._material_strength_slider)
        self._material_strength_label = fluentqt.Label(
            f"{self._material_strength}%", strength_host
        )
        self._material_strength_label.setMinimumWidth(44)
        strength_row.addWidget(self._material_strength_label)
        self._material_strength_card = self._row(
            group, "材质通透度", "0% 纯色，越高越透", strength_host
        )
        self._sync_material_strength_state()

        self._font_combo = fluentqt.ComboBox(self)
        self._font_combo.setMinimumWidth(160)
        self._fill_combo(self._font_combo, available_fonts(), self._font_family)
        self._font_combo.setToolTip("只列出本机已装的字体；选「系统默认」跟随 Windows 设置")
        self._font_combo.currentIndexChanged.connect(self._on_font_changed)
        self._row(group, "字体", "整个界面使用的字体，立即生效", self._font_combo)

        self._motion_box = _SwitchCheck(self._motion_enabled, self)
        self._motion_box.setChecked(self._motion_enabled)
        self._motion_box.setToolTip("关掉后所有过渡立即完成。远程桌面、录屏或低配机器上更跟手。")
        self._motion_box.toggled.connect(self._on_motion_toggled)
        self._row(group, "界面动画", "卡片淡入、窗口滑入等过渡效果", self._motion_box)

    # ---- 启动 ----
    def _build_startup(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "启动")

        self._startup_combo = fluentqt.ComboBox(self)
        self._startup_combo.setMinimumWidth(190)
        options: list[tuple[str, str]] = [
            ("全部设备", "all"),
            ("智能场景", "scenes"),
            ("运行日志", "logs"),
        ]
        for home_id, name in self._families:
            options.append((f"家庭 · {name}", f"home:{home_id}"))
        current_index = 0
        for index, (label, key) in enumerate(options):
            self._startup_combo.addItem(label, key)
            if key == self._startup_view:
                current_index = index
        self._startup_combo.setCurrentIndex(current_index)
        self._startup_combo.currentIndexChanged.connect(self._on_startup_changed)
        self._row(group, "启动时默认打开", "登录后自动切换到这个分类", self._startup_combo)

        self._autostart_box = _SwitchCheck(self._autostart_enabled, self)
        self._autostart_box.setChecked(self._autostart_enabled)
        self._autostart_box.toggled.connect(self._on_autostart_toggled)
        if not autostart.supported():
            self._autostart_box.setVisible(False)
        self._row(
            group,
            "开机自启动",
            "登录 Windows 后自动运行，静默到托盘",
            self._autostart_box,
        )


    # ---- 更新 ----
    def _build_update(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "更新")

        self._check_btn = fluentqt.Button("检查更新", self)
        self._check_btn.setFluentStyle(fluentqt.Button.ButtonStyle.Subtle)
        self._check_btn.setCursor(Qt.PointingHandCursor)
        self._check_btn.clicked.connect(self._on_check_update)
        self._row(
            group,
            "软件更新",
            f"当前版本 v{VERSION} · 从 GitHub 仓库拉取最新版本",
            self._check_btn,
        )

        card = fluentqt.Card(self)
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 12, 16, 12)
        card_layout.setSpacing(8)
        self._update_status = fluentqt.Label(
            "源码运行时直接 git pull；打包版会下载新包、替换后自动重启。",
            card,
        )
        self._update_status.setWordWrap(True)
        self._update_status.setStyleSheet(f"color: {theme().palette.text_2};")
        card_layout.addWidget(self._update_status)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self._apply_btn = fluentqt.Button("立即更新", card)
        self._apply_btn.setFluentStyle(fluentqt.Button.ButtonStyle.Accent)
        self._apply_btn.setCursor(Qt.PointingHandCursor)
        self._apply_btn.clicked.connect(self._on_apply_update)
        self._apply_btn.hide()
        buttons.addWidget(self._apply_btn)
        self._install_btn = fluentqt.Button("重启并安装", card)
        self._install_btn.setFluentStyle(fluentqt.Button.ButtonStyle.Accent)
        self._install_btn.setCursor(Qt.PointingHandCursor)
        self._install_btn.clicked.connect(self._on_install)
        self._install_btn.hide()
        buttons.addWidget(self._install_btn)
        buttons.addStretch(1)
        card_layout.addLayout(buttons)
        layout.addWidget(card)

    def _set_update_status(self, text: str, level: str = "idle") -> None:
        self._update_level = level
        palette = theme().palette
        colour = {
            "ok": palette.ok,
            "warn": palette.warn,
            "error": palette.danger,
        }.get(level, palette.text_3)
        self._update_status.setText(text)
        self._update_status.setStyleSheet(f"color: {colour};")

    def _on_check_update(self) -> None:
        if self._update_busy:
            return
        if self._latest is not None and time.monotonic() - self._last_check_at < 60:
            self._on_update_found(self._latest)
            return
        self._update_busy = True
        self._check_btn.setEnabled(False)
        self._apply_btn.hide()
        self._install_btn.hide()
        self._set_update_status("正在检查…")
        run_async(updater.fetch_latest, self._on_update_found, self._on_update_error)

    def _on_update_found(self, release: updater.Release) -> None:
        self._update_busy = False
        self._last_check_at = time.monotonic()
        self._check_btn.setEnabled(True)
        self._latest = release
        if updater.is_newer(release.version, VERSION):
            self._set_update_status(
                f"发现新版本 v{release.version}（当前 v{VERSION}）", "ok"
            )
            self._apply_btn.setText(
                "拉取更新" if updater.source_root() is not None else "下载并更新"
            )
            self._apply_btn.show()
        else:
            self._set_update_status(f"已是最新版本（v{VERSION}）", "ok")
            self._apply_btn.hide()

    def _on_update_error(self, error: BaseException) -> None:
        self._update_busy = False
        self._check_btn.setEnabled(True)
        self._apply_btn.hide()
        self._set_update_status(str(error), "error")

    def _on_apply_update(self) -> None:
        if self._update_busy or self._latest is None:
            return
        self._update_busy = True
        self._apply_btn.setEnabled(False)

        if updater.source_root() is not None:
            self._set_update_status("正在拉取代码…")
            run_async(updater.git_pull, self._on_git_pulled, self._on_apply_error)
            return

        dest = Path(tempfile.gettempdir()) / f"{updater.APP_NAME}-update.zip"
        self._progress.update(done=0, total=self._latest.zip_size, state="downloading")
        self._progress_timer.start()
        self._set_update_status("准备下载…")

        url = self._latest.zip_url

        def job() -> str:
            path = updater.download(url, dest, self._progress)
            return str(updater.stage(path))

        run_async(job, self._on_staged, self._on_apply_error)

    def _refresh_progress(self) -> None:
        done = int(self._progress.get("done") or 0)
        total = int(self._progress.get("total") or 0)
        if self._progress.get("state") == "done":
            self._progress_timer.stop()
            self._set_update_status("下载完成，正在解压…")
            return
        if total:
            percent = min(99, int(done * 100 / total))
            self._set_update_status(
                f"下载中 {percent}%（{done / 1048576:.0f}/{total / 1048576:.0f} MB）"
            )
        else:
            self._set_update_status(f"下载中 {done / 1048576:.1f} MB")

    def _on_staged(self, new_dir: str) -> None:
        self._progress_timer.stop()
        self._update_busy = False
        self._staged_dir = str(new_dir)
        self._set_update_status(
            f"v{self._latest.version if self._latest else ''} 已准备好，"
            "点「重启并安装」完成更新",
            "ok",
        )
        self._apply_btn.hide()
        self._install_btn.show()

    def _on_install(self) -> None:
        if self._staged_dir:
            self.update_ready.emit(self._staged_dir)

    def _on_git_pulled(self, message: str) -> None:
        self._update_busy = False
        self._apply_btn.setEnabled(True)
        self._set_update_status(message, "ok")
        if "重启" in message:
            self._set_update_status(f"{message}（关掉本程序重新打开即可）", "ok")

    def _on_apply_error(self, error: BaseException) -> None:
        self._progress_timer.stop()
        self._update_busy = False
        self._apply_btn.setEnabled(True)
        self._set_update_status(str(error), "error")

    # ---- 账号 ----
    def _build_account(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "账号")

        logout = fluentqt.Button("退出登录并删除本地会话", self)
        logout.setFluentStyle(fluentqt.Button.ButtonStyle.Standard)
        logout.setCursor(Qt.PointingHandCursor)
        logout.clicked.connect(self._on_logout)
        account_card = self._row(
            group,
            "当前账号",
            f"{self._account or '未登录'} · 凭据明文保存在本机",
            logout,
        )
        account_card.setToolTip(
            "登录凭据以明文保存在 ~/.huawei_smartlife/session.json，仅本机使用。"
        )

    # ---- 摄像头 ----
    def _build_camera(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "摄像头")

        max_percent = round(audio_module.MAX_VOLUME * 100)
        host = QWidget()
        row = QHBoxLayout(host)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._volume_slider = fluentqt.Slider(Qt.Horizontal, host)
        self._volume_slider.setRange(MIN_VOLUME_PERCENT, max_percent)
        self._volume_slider.setSingleStep(10)
        self._volume_slider.setPageStep(50)
        self._volume_slider.setValue(round(self._default_volume * 100))
        self._volume_slider.setFixedWidth(140)
        self._volume_slider.setToolTip("打开摄像头画面时的初始音量；超过 100% 是软件增益")
        self._volume_slider.valueChanged.connect(self._on_volume_slider)
        row.addWidget(self._volume_slider)
        self._volume_label = fluentqt.Label("", host)
        self._volume_label.setMinimumWidth(52)
        row.addWidget(self._volume_label)
        self._refresh_volume_label()
        volume_card = self._row(
            group,
            "默认音量",
            "超过 100% 是软件增益",
            host,
        )
        volume_card.setToolTip(
            "打开摄像头画面时的初始音量；摄像头麦克风偏小声就往右推，"
            "超过 100% 是软件增益"
        )

    def _refresh_volume_label(self) -> None:
        percent = self._volume_slider.value()
        text = f"{percent}%"
        if percent > 100:
            text += " 增强"
        self._volume_label.setText(text)

    def _on_volume_slider(self, value: int) -> None:
        self._default_volume = value / 100.0
        self._refresh_volume_label()
        self.default_volume_changed.emit(self._default_volume)

    # ---- 桌面磁贴 ----
    def _build_tiles(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "桌面磁贴")

        size_host = QWidget()
        size_row = QHBoxLayout(size_host)
        size_row.setContentsMargins(0, 0, 0, 0)
        size_row.setSpacing(6)
        self._tile_size_combo = fluentqt.ComboBox(size_host)
        self._tile_size_combo.setMinimumWidth(92)
        self._fill_combo(
            self._tile_size_combo,
            [("紧凑", "compact"), ("标准", "standard"), ("大", "large"), ("卡片", "card")],
            self._tile_size,
        )
        self._tile_size_combo.setToolTip(
            "卡片尺寸会显示温度加减和模式切换（设备支持时），\n"
            "其它尺寸只放图标、名称、状态和电源键"
        )
        self._tile_size_combo.currentIndexChanged.connect(self._on_tile_size)
        size_row.addWidget(self._tile_size_combo)
        self._tile_align_combo = fluentqt.ComboBox(size_host)
        self._tile_align_combo.setMinimumWidth(104)
        self._fill_combo(
            self._tile_align_combo,
            [("自由摆放", "free"), ("网格对齐", "grid"), ("贴边吸附", "edge")],
            self._tile_align,
        )
        self._tile_align_combo.setToolTip(
            "网格对齐：松手时按磁贴大小吸附成整齐的格子（块与块之间留固定间隙）\n"
            "贴边吸附：靠近屏幕边缘时自动贴上去"
        )
        self._tile_align_combo.currentIndexChanged.connect(self._on_tile_align)
        size_row.addWidget(self._tile_align_combo)
        self._row(group, "尺寸与对齐", "磁贴大小与拖动松手时的吸附方式", size_host)

        self._tile_summary_box = _SwitchCheck(self._tile_show_summary, self)
        self._tile_summary_box.setChecked(self._tile_show_summary)
        self._tile_summary_box.setToolTip("紧凑尺寸下会自动省掉这一行，避免挤在一起")
        self._tile_summary_box.toggled.connect(self.tile_summary_changed.emit)
        self._row(group, "显示状态文字", "磁贴上的温度、亮度这类读数", self._tile_summary_box)

        opacity_host = QWidget()
        opacity_row = QHBoxLayout(opacity_host)
        opacity_row.setContentsMargins(0, 0, 0, 0)
        opacity_row.setSpacing(8)
        self._tile_opacity_slider = fluentqt.Slider(Qt.Horizontal, opacity_host)
        self._tile_opacity_slider.setRange(20, 100)
        self._tile_opacity_slider.setValue(self._tile_opacity)
        self._tile_opacity_slider.setFixedWidth(130)
        self._tile_opacity_slider.setToolTip(
            "卡片底色有多不透明。壁纸层下这个值直接决定透出多少壁纸；20% 时几乎是玻璃"
        )
        self._tile_opacity_slider.valueChanged.connect(self._on_tile_opacity)
        opacity_row.addWidget(self._tile_opacity_slider)
        self._tile_opacity_label = fluentqt.Label(f"{self._tile_opacity}%", opacity_host)
        self._tile_opacity_label.setMinimumWidth(44)
        opacity_row.addWidget(self._tile_opacity_label)
        self._row(group, "卡片不透明度", "壁纸层下决定透出多少壁纸", opacity_host)

        self._tile_wallpaper_box = _SwitchCheck(self._tile_wallpaper, self)
        self._tile_wallpaper_box.setChecked(self._tile_wallpaper)
        self._tile_wallpaper_box.setToolTip(
            "开启后磁贴是桌面的一部分：其它窗口会正常盖住它，按 Win+D 显示桌面时它还在。\n"
            "关闭则当作普通小窗口（Win+D 会一起收走）。"
        )
        self._tile_wallpaper_box.toggled.connect(self.tile_wallpaper_changed.emit)
        self._row(group, "钉在桌面壁纸层", "成为桌面的一部分，Win+D 时它还在", self._tile_wallpaper_box)

        self._tile_locked_box = _SwitchCheck(self._tile_locked, self)
        self._tile_locked_box.setChecked(self._tile_locked)
        self._tile_locked_box.setToolTip("锁定后整块磁贴拖不动；右键磁贴也能直接开关这一项")
        self._tile_locked_box.toggled.connect(self.tile_locked_changed.emit)
        self._row(group, "锁定位置", "防误碰拖动，电源键照样能点", self._tile_locked_box)

        self._tile_click_through_box = _SwitchCheck(self._tile_click_through, self)
        self._tile_click_through_box.setChecked(self._tile_click_through)
        self._tile_click_through_box.setToolTip(
            "开启后点磁贴等于点到它下面的桌面图标 / 窗口，磁贴只用来「看」。\n"
            "此时磁贴上的电源键和右键菜单都点不到，"
            "要关掉请回到这里，或用托盘菜单的「磁贴点击穿透」。"
        )
        self._tile_click_through_box.toggled.connect(self.tile_click_through_changed.emit)
        self._row(
            group,
            "点击穿透",
            "鼠标直接落到下面的桌面图标上，磁贴只显示不拦截点击",
            self._tile_click_through_box,
        )

    # ---- 托盘右键菜单 ----
    def _build_tray_menu(self, layout: QVBoxLayout) -> None:
        """一张紧凑卡片 + 两列复选框：8 个条目按行排开只占四行高度。"""
        card = fluentqt.Card(self)
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 12, 16, 12)
        box.setSpacing(4)

        title = QLabel("托盘菜单", card)
        title.setStyleSheet(
            f"font-size: 13px; font-weight: 600; color: {theme().palette.text};"
            " background: transparent;"
        )
        self._tray_title = title
        box.addWidget(title)
        hint = QLabel("勾选要出现在托盘右键菜单里的条目；「退出」始终显示。改完立即生效。", card)
        hint.setStyleSheet(
            f"font-size: 11px; color: {theme().palette.text_3}; background: transparent;"
        )
        hint.setWordWrap(True)
        self._tray_hint = hint
        box.addWidget(hint)

        grid_host = QWidget(card)
        grid_host.setStyleSheet("background: transparent;")
        grid = QGridLayout(grid_host)
        grid.setContentsMargins(0, 6, 0, 0)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)
        grid.setColumnStretch(0, 1)
        grid.setColumnStretch(1, 1)
        self._tray_menu_boxes: dict[str, QCheckBox] = {}
        for index, (key, label) in enumerate(TRAY_MENU_ITEMS):
            check = fluentqt.CheckBox(label, grid_host)
            check.setChecked(key in self._tray_menu_items)
            check.setCursor(Qt.PointingHandCursor)
            check.toggled.connect(self._on_tray_menu_toggled)
            self._tray_menu_boxes[key] = check
            grid.addWidget(check, index // 2, index % 2)
        box.addWidget(grid_host)
        layout.addWidget(card)

    def _on_tray_menu_toggled(self, _checked: bool) -> None:
        picked = [
            key
            for key, _label in TRAY_MENU_ITEMS
            if key in self._tray_menu_boxes and self._tray_menu_boxes[key].isChecked()
        ]
        if picked == self._tray_menu_items:
            return
        self._tray_menu_items = picked
        self.tray_menu_changed.emit(picked)

    @staticmethod
    def _fill_combo(combo, options: list[tuple[str, str]], current: str) -> None:
        index = 0
        for position, (label, key) in enumerate(options):
            combo.addItem(label, key)
            if key == current:
                index = position
        combo.setCurrentIndex(index)

    def _on_tile_size(self, index: int) -> None:
        key = self._tile_size_combo.itemData(index)
        if key:
            self._tile_size = str(key)
            self.tile_size_changed.emit(self._tile_size)

    def _on_tile_align(self, index: int) -> None:
        key = self._tile_align_combo.itemData(index)
        if key:
            self._tile_align = str(key)
            self.tile_align_changed.emit(self._tile_align)

    def _on_font_changed(self, index: int) -> None:
        key = self._font_combo.itemData(index)
        self._font_family = str(key or "")
        self.font_changed.emit(self._font_family)

    def _on_tile_opacity(self, value: int) -> None:
        self._tile_opacity = int(value)
        self._tile_opacity_label.setText(f"{value}%")
        self.tile_opacity_changed.emit(int(value))

    # ---- 桌面挂件 ----
    def _build_board(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "桌面挂件")

        self._camera_combo = fluentqt.ComboBox(self)
        self._camera_combo.setMinimumWidth(190)
        self._camera_combo.addItem("跟随上次查看的那台", "")
        for label, key in self._cameras:
            self._camera_combo.addItem(label, key)
        current_index = 0
        for index in range(self._camera_combo.count()):
            if str(self._camera_combo.itemData(index)) == self._camera_default:
                current_index = index
                break
        self._camera_combo.setCurrentIndex(current_index)
        self._camera_combo.currentIndexChanged.connect(self._on_camera_default_changed)
        if not self._cameras:
            self._camera_combo.setEnabled(False)
        self._row(
            group,
            "相机按钮默认看",
            "挂件标题栏相机按钮点开就看这台",
            self._camera_combo,
        )

        self._board_restore_box = _SwitchCheck(self._board_restore, self)
        self._board_restore_box.setChecked(self._board_restore)
        self._board_restore_box.toggled.connect(self._on_board_restore_toggled)
        self._row(
            group,
            "启动时恢复上次打开的桌面挂件",
            "位置、贴边状态、锁定与收起都会一并恢复",
            self._board_restore_box,
        )

    # ---- 诊断 ----
    def _build_diagnosis(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "诊断")

        self._advanced_box = _SwitchCheck(self._device_advanced, self)
        self._advanced_box.setChecked(self._device_advanced)
        self._advanced_box.toggled.connect(self._on_device_advanced_toggled)
        self._row(
            group,
            "设备详情显示高级信息",
            "展示只读诊断字段（信号、电压、原始数据）与协议命令面板",
            self._advanced_box,
        )

        self._raw_box = _SwitchCheck(self._raw_protocol, self)
        self._raw_box.setChecked(self._raw_protocol)
        self._raw_box.toggled.connect(self._on_raw_protocol_toggled)
        self._row(
            group,
            "运行日志显示原始协议报文",
            "直接输出 MQTT 原始 JSON，不再翻译成中文摘要",
            self._raw_box,
        )

        self._capture_box = _SwitchCheck(self._capture_enabled, self)
        self._capture_box.setChecked(self._capture_enabled)
        self._capture_box.toggled.connect(self._on_capture_toggled)
        self._row(
            group,
            "协议调试订阅",
            "订阅账号下所有 MQTT 消息，排查协议时用；日志会明显变多",
            self._capture_box,
        )

    # ---- 关于 ----
    def _build_about(self, layout: QVBoxLayout) -> None:
        group = self._group(layout, "关于")
        about = self._hint(
            f"华为智慧生活 PC 控制台 v{VERSION} · 非官方客户端\n"
            "基于社区对智慧生活云端协议的逆向研究实现，华为未开放官方 API，"
            "接口可能随版本更新失效。仅供个人学习与研究使用。",
            group,
        )
        about.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(about)

    def _hint(self, text: str, parent: QWidget | None = None) -> QLabel:
        label = fluentqt.Label(text, parent)
        label.setWordWrap(True)
        label.setStyleSheet(f"color: {theme().palette.text_3}; font-size: 12px;")
        if not hasattr(self, "_hint_labels"):
            self._hint_labels = []
        self._hint_labels.append(label)
        return label

    def apply_theme(self) -> None:
        """在设置窗口里切深浅色时，刷新那些写死颜色、不会自动跟主题的标签。"""
        palette = theme().palette
        self._title_label.setStyleSheet(
            f"font-size: 24px; font-weight: 600; color: {palette.text};"
        )
        if hasattr(self, "_tray_title"):
            self._tray_title.setStyleSheet(
                f"font-size: 13px; font-weight: 600; color: {palette.text};"
                " background: transparent;"
            )
            self._tray_hint.setStyleSheet(
                f"font-size: 11px; color: {palette.text_3}; background: transparent;"
            )
        for label in self._hint_labels:
            label.setStyleSheet(f"color: {palette.text_3}; font-size: 12px;")
        if hasattr(self, "_update_status"):
            colour = {
                "ok": palette.ok,
                "warn": palette.warn,
                "error": palette.danger,
            }.get(getattr(self, "_update_level", "idle"), palette.text_3)
            self._update_status.setStyleSheet(f"color: {colour};")
        self.update()

    def _fit_to_screen(self) -> None:
        content = self._scroll.widget()
        body = content.sizeHint().height() if content is not None else 480
        natural = body + 120
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            # 封顶 660px：设置项变多后自然高度能到 1100+，整窗撑满屏幕很难看，
            # 超出的部分交给中间滚动区
            height = min(
                natural,
                max(420, min(660, int(screen.availableGeometry().height() * 0.8))),
            )
        else:
            height = min(natural, 660)
        self.resize(self.width(), height)

    # ==================================================================
    # 回调
    # ==================================================================
    def set_autostart(self, checked: bool) -> None:
        self._autostart_enabled = bool(checked)
        blocker = self._autostart_box.blockSignals(True)
        self._autostart_box.setChecked(self._autostart_enabled)
        self._autostart_box.blockSignals(blocker)

    def _on_material_pick(self, key: str) -> None:
        material = normalize_material(key)
        if material == self._window_material:
            return
        self._window_material = material
        # 换材质回到该材质的默认通透度
        self._material_strength = DEFAULT_STRENGTH.get(material, 0)
        self._material_strength_slider.blockSignals(True)
        self._material_strength_slider.setValue(self._material_strength)
        self._material_strength_slider.blockSignals(False)
        self._material_strength_label.setText(f"{self._material_strength}%")
        self._sync_material_strength_state()
        self.window_material_changed.emit(material)

    def _sync_material_strength_state(self) -> None:
        """纯色没有通透度可调，整行置灰。"""
        enabled = self._window_material != "solid"
        self._material_strength_slider.setEnabled(enabled)
        if hasattr(self, "_material_strength_card"):
            self._material_strength_card.setEnabled(enabled)

    def _on_material_strength(self, value: int) -> None:
        self._material_strength = int(value)
        self._material_strength_label.setText(f"{self._material_strength}%")
        self.window_material_strength_changed.emit(self._material_strength)

    def _on_motion_toggled(self, checked: bool) -> None:
        self._motion_enabled = bool(checked)
        self.motion_changed.emit(self._motion_enabled)

    def _on_device_advanced_toggled(self, checked: bool) -> None:
        self._device_advanced = bool(checked)
        self.device_advanced_changed.emit(self._device_advanced)

    def _on_raw_protocol_toggled(self, checked: bool) -> None:
        self._raw_protocol = bool(checked)
        self.raw_protocol_changed.emit(self._raw_protocol)

    def _on_capture_toggled(self, checked: bool) -> None:
        self._capture_enabled = bool(checked)
        self.capture_changed.emit(self._capture_enabled)

    def _on_startup_changed(self, index: int) -> None:
        key = self._startup_combo.itemData(index)
        if isinstance(key, str):
            self.startup_view_changed.emit(key)

    def _on_camera_default_changed(self, index: int) -> None:
        key = self._camera_combo.itemData(index)
        self.camera_default_changed.emit("" if key is None else str(key))

    def _on_board_restore_toggled(self, checked: bool) -> None:
        self._board_restore = bool(checked)
        self.board_restore_changed.emit(self._board_restore)

    def _on_autostart_toggled(self, checked: bool) -> None:
        self._autostart_enabled = bool(checked)
        self.autostart_changed.emit(self._autostart_enabled)

    def _on_logout(self) -> None:
        self.logout_requested.emit()
        self.accept()
