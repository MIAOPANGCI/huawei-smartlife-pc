"""桌面挂件旁的摄像头实时画面浮层。

为什么单独做一个浮层，而不是直接弹 CameraDialog：
CameraDialog 是「配置 + 播放」的完整窗口（760×600，带 IP / 账号 / 扫描局域网 /
码流识别），从桌面挂件点开只为瞄一眼画面，把这些表单一起端出来太重。这个浮层
只负责看画面——要改配置点它的滑杆按钮回大窗口，两边各司其职。

读帧与绘制直接复用 CameraDialog 的 ``FrameGrabber`` / ``VideoView``：同一路流的
解码参数（缓冲区只留最新帧、断流阈值）必须一致，各写一份迟早跑偏。
"""

from __future__ import annotations

import time

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QThread, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QImage
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from huawei_smartlife.camera import RtspCamera, port_open

from . import audio as audio_module
from .dialogs.camera_dialog import FrameGrabber, VideoView, have_opencv
from .theme import theme
from .widgets.glyph_icons import make_icon
from .widgets.labels import ElidedLabel
from .widgets.rounded_surface import RoundedSurface
from .widgets.volume_menu import show_volume_menu, volume_label

VIDEO_WIDTH = 480
VIDEO_HEIGHT = 270
PADDING = 10
BAR_HEIGHT = 30


class _PortProbe(QThread):
    """开流前先探端口。

    cv2 在地址不通时会死等内部 30 秒上限才报错（``CAP_PROP_OPEN_TIMEOUT_MSEC``
    实测无效），在浮层里干等半分钟等于「点了没反应」，所以先花 1 秒问端口。
    """

    done = Signal(bool)

    def __init__(self, host: str, port: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self._port = port

    def run(self) -> None:  # noqa: D401 - QThread 接口
        try:
            self.done.emit(port_open(self._host, self._port, timeout=1.2))
        except Exception:  # noqa: BLE001 - 探测失败等同于连不上，不能把界面带崩
            self.done.emit(False)


class CameraPopup(QWidget):
    """桌面挂件旁的实时画面小窗。"""

    configure_requested = Signal(str)   # key：回完整窗口改配置
    target_changed = Signal(str)        # 用户切到了另一台（外面据此记住它）
    closed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        # 独立顶层窗口（parent=None）：主窗口收进托盘、挂件缩回，画面都不该跟着没
        super().__init__(
            None,
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("华为智慧生活 · 实时画面")
        self._targets: list[dict] = []
        self._index = 0
        self._camera: RtspCamera | None = None
        self._grabber: FrameGrabber | None = None
        self._probe: _PortProbe | None = None
        self._token = 0                      # 连接代号：迟到的回调一律作废
        self._drag_offset: QPoint | None = None
        self._frame_count = 0
        self._fps_from = time.monotonic()
        self._size_text = "—"
        self._stream_try = ""            # 这一轮用的是哪路码流
        self._fallback_done = False      # 子码流失败后是否已经回退过主码流
        self._opened = False
        self._wait_secs = 0
        self._wait_timer = QTimer(self)
        self._wait_timer.setInterval(1000)
        self._wait_timer.timeout.connect(self._on_wait_tick)
        self._icon_buttons: list[tuple[QPushButton, str]] = []
        self._audio = audio_module.CameraAudio(self)
        self._audio.failed.connect(self._on_audio_failed)
        # 用户在这个浮层里开过声音没有：切换摄像头时沿用，但每次重开浮层不重置
        self._audio_wanted = False
        self._build()
        self.refresh_icons()

    # ==================================================================
    # 构建
    # ==================================================================
    def _build(self) -> None:
        shell = QVBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)

        surface = RoundedSurface(radius=14)
        shell.addWidget(surface)

        layout = QVBoxLayout(surface)
        layout.setContentsMargins(PADDING, 8, PADDING, 8)
        layout.setSpacing(6)

        layout.addWidget(self._build_topbar())

        self._view = VideoView(minimum=(1, 1))
        self._view.setFixedSize(VIDEO_WIDTH, VIDEO_HEIGHT)
        self._view.set_hint("准备中…")
        layout.addWidget(self._view)

        layout.addLayout(self._build_status())

        self.setFixedWidth(VIDEO_WIDTH + PADDING * 2)

    def _build_topbar(self) -> QWidget:
        bar = QWidget()
        bar.setFixedHeight(BAR_HEIGHT)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(2, 0, 0, 0)
        layout.setSpacing(2)

        self._name_label = ElidedLabel("摄像头")
        self._name_label.setObjectName("PopoverTitle")
        layout.addWidget(self._name_label, 1)

        self._prev_btn = self._nav_button("‹", "上一台")
        self._prev_btn.clicked.connect(lambda: self._step(-1))
        layout.addWidget(self._prev_btn)

        self._next_btn = self._nav_button("›", "下一台")
        self._next_btn.clicked.connect(lambda: self._step(1))
        layout.addWidget(self._next_btn)

        self._config_btn = self._icon_button("sliders", "配置这台摄像头")
        self._config_btn.clicked.connect(self._on_configure)
        layout.addWidget(self._config_btn)

        # 声音：浮层是"瞄一眼"用的，默认不吵人；点过喇叭就记住，下次打开沿用
        self._audio_btn = QPushButton()
        self._audio_btn.setObjectName("PopoverButton")
        self._audio_btn.setFixedSize(24, 24)
        self._audio_btn.setIconSize(QSize(14, 14))
        self._audio_btn.setCursor(Qt.PointingHandCursor)
        self._audio_btn.setFlat(True)
        self._audio_btn.clicked.connect(self._toggle_audio)
        # 右键调音量（和单台画面窗、多路同屏一致）
        self._audio_btn.setContextMenuPolicy(Qt.CustomContextMenu)
        self._audio_btn.customContextMenuRequested.connect(self._show_volume_menu)
        layout.addWidget(self._audio_btn)
        self._refresh_audio_icon()

        close_btn = self._icon_button("close", "关闭画面")
        close_btn.clicked.connect(self.hide)
        layout.addWidget(close_btn)

        bar.mousePressEvent = self._bar_press      # type: ignore[method-assign]
        bar.mouseMoveEvent = self._bar_move        # type: ignore[method-assign]
        bar.mouseReleaseEvent = self._bar_release  # type: ignore[method-assign]
        self._topbar = bar
        return bar

    def _nav_button(self, text: str, tooltip: str) -> QPushButton:
        button = QPushButton(text)
        button.setObjectName("PopoverButton")
        button.setFixedSize(22, 22)
        button.setToolTip(tooltip)
        button.setCursor(Qt.PointingHandCursor)
        button.setFlat(True)
        # 通用 QPushButton 是 7px 14px 的内边距，22px 宽的按钮扣掉 28px 后
        # 文字区成了负数，箭头直接被裁没了（看起来就是"按钮没显示"）。
        button.setStyleSheet("font-size: 16px; padding: 0;")
        return button

    def _icon_button(self, name: str, tooltip: str) -> QPushButton:
        button = QPushButton()
        button.setObjectName("PopoverButton")
        button.setFixedSize(24, 24)
        button.setIconSize(QSize(14, 14))
        button.setToolTip(tooltip)
        button.setCursor(Qt.PointingHandCursor)
        button.setFlat(True)
        self._icon_buttons.append((button, name))
        return button

    # ---- 声音 ----
    def _refresh_audio_icon(self) -> None:
        on = self._audio.playing
        self._audio_btn.setIcon(
            make_icon("sound" if on else "mute", theme().palette.text_2, 14)
        )
        hint = volume_label(self._audio.volume)
        action = "关掉这一路的声音" if on else "听这一路的声音"
        self._audio_btn.setToolTip(f"{action}（{hint}）；右键调音量")

    def _show_volume_menu(self, _pos) -> None:
        show_volume_menu(self._audio_btn, self._audio.volume, self._pick_volume)

    def _pick_volume(self, value: float) -> None:
        self._audio.set_volume(value)
        self._refresh_audio_icon()

    def set_audio_volume(self, value: float) -> None:
        """由设置里的「默认音量」统一调整。"""
        self._audio.set_volume(value)
        self._refresh_audio_icon()

    def _toggle_audio(self) -> None:
        if self._audio.playing:
            self._audio.stop()
            self._audio_wanted = False
        else:
            camera = self._camera
            if camera is None:
                self._audio_btn.setToolTip("画面还没连上，连上再点")
                return
            ok, reason = audio_module.available()
            if not ok:
                # 不禁用按钮：声卡被独占 / 蓝牙刚断开都可能是临时的，
                # 一旦禁用，换好设备再点也没反应，只能重开窗口
                self._audio_btn.setToolTip(f"{reason}（点一下可重试）")
                return
            self._audio.play(camera.rtsp_url)
            self._audio_wanted = True
        self._refresh_audio_icon()

    def _start_audio(self) -> None:
        """画面通了之后：上次开着声音就继续开，否则保持安静。"""
        if not self._audio_wanted or self._camera is None:
            self._refresh_audio_icon()
            return
        ok, reason = audio_module.available()
        if not ok:
            self._audio_btn.setToolTip(f"{reason}（点一下可重试）")
            return
        self._audio.play(self._camera.rtsp_url)
        self._refresh_audio_icon()

    def _on_audio_failed(self, message: str) -> None:
        # 没声音不影响看画面，标在按钮上即可。
        # 注意别 setEnabled(False)：声音线程偶发失败很常见（设备被占用、码流刚断），
        # 禁用之后用户再点也毫无反应，看起来就是"按钮坏了"。
        self._refresh_audio_icon()
        self._audio_btn.setEnabled(True)
        self._audio_btn.setToolTip(f"{message}（再点一次可重试）")

    def _build_status(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 2, 0)
        row.setSpacing(6)

        self._dot = QLabel("●")
        self._dot.setStyleSheet(f"color: {theme().palette.text_3}; font-size: 10px;")
        row.addWidget(self._dot)

        self._status = QLabel("")
        self._status.setObjectName("Caption")
        row.addWidget(self._status, 1)

        self._retry = QPushButton("重试")
        self._retry.setObjectName("LinkButton")
        self._retry.setCursor(Qt.PointingHandCursor)
        self._retry.clicked.connect(lambda: self.start())
        self._retry.hide()
        row.addWidget(self._retry)
        return row

    def refresh_icons(self) -> None:
        color = theme().palette.text_2
        for button, name in self._icon_buttons:
            button.setIcon(make_icon(name, color, 14, width=1.4))
        # 喇叭图标随播放状态变，不能塞进 _icon_buttons（那边是固定图标名）
        if hasattr(self, "_audio_btn"):
            self._refresh_audio_icon()

    # ==================================================================
    # 数据
    # ==================================================================
    def set_targets(self, targets: list[dict], preferred: str = "") -> None:
        """targets: ``[{key, name, config}]``，顺序由调用方排好。

        注意这个接口**不负责猜**该看哪台：``preferred`` 是调用方给的
        「上次看的那台」，没有才退回当前这台、再退回第一个。拿名字或顺序
        去猜"用户大概想看哪台"是猜不准的——三台摄像头时猜错就是每次都要
        多按两下箭头。

        刷新时也尽量停在原来那台：设备列表每次刷新都会重传一遍，
        要是每次都跳回第一台，用户看到一半的画面就被切走了。
        """
        current = self.current()
        keep_key = preferred or (str(current.get("key")) if current else "")
        self._targets = list(targets)
        self._index = 0
        if keep_key:
            for index, target in enumerate(self._targets):
                if str(target.get("key")) == keep_key:
                    self._index = index
                    break
        self._sync_nav()

    def current(self) -> dict | None:
        if not self._targets:
            return None
        return self._targets[max(0, min(self._index, len(self._targets) - 1))]

    def _sync_nav(self) -> None:
        multi = len(self._targets) > 1
        self._prev_btn.setVisible(multi)
        self._next_btn.setVisible(multi)

    def reload_config(self, key: str, config: dict) -> None:
        """完整窗口保存配置后同步过来；正在看这台就重连一次。"""
        for target in self._targets:
            if str(target.get("key")) == key:
                target["config"] = dict(config)
                if self.current() is target and self.isVisible():
                    self.start()
                return

    # ==================================================================
    # 定位
    # ==================================================================
    def show_for(self, anchor: QRect) -> None:
        """贴着挂件弹出：优先放它左边（挂件常贴屏幕右侧），放不下改右边。"""
        self.adjustSize()
        width, height = self.width(), self.height()
        screen = QGuiApplication.screenAt(anchor.center()) or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen else QRect(0, 0, 1280, 800)

        gap = 10
        if anchor.left() - gap - width >= area.left():
            x = anchor.left() - gap - width
        elif anchor.right() + gap + width <= area.right():
            x = anchor.right() + gap
        else:
            x = area.right() - width

        # 底部对齐挂件，避免盖住用户刚点的那个按钮
        y = anchor.bottom() - height
        x = max(area.left(), min(x, area.right() - width))
        y = max(area.top(), min(y, area.bottom() - height))
        self.move(x, y)
        self.show()
        self.raise_()
        self.activateWindow()
        self.start()

    # ==================================================================
    # 播放
    # ==================================================================
    def start(self) -> None:
        self.stop()
        target = self.current()
        if target is None:
            self._name_label.setText("摄像头")
            self._view.set_hint("没有可看的摄像头")
            self._set_status("先在主界面添加摄像头", "warn")
            return

        name = str(target.get("name") or "摄像头")
        self._name_label.setText(name)
        self._sync_nav()
        cfg = target.get("config") or {}
        host = str(cfg.get("host") or "").strip()

        if not host:
            self._view.set_hint(
                f"「{name}」还没填地址\n点右上角的滑杆按钮去配置 IP 与账号"
            )
            self._set_status("未配置", "warn")
            self._show_retry(False)
            return

        if not have_opencv():
            self._view.set_hint("未安装 opencv-python，无法内嵌播放")
            self._set_status("缺少 opencv-python：pip install opencv-python", "error")
            self._show_retry(False)
            return

        # 浮层只有 480×270，"瞄一眼"用子码流足够，而且**必须**优先子码流：
        # 这台摄像头的主码流只肯同时给一两路，被主界面 / 多路同屏 / 手机 App 占着时，
        # 第二路实测要 11.5 秒才 isOpened、首帧还读不到——表现就是一直"正在连接"。
        # 子码流实测两路并发都在 3 秒内出帧。设备没有子码流时由 _on_failed 回退主码流。
        self._fallback_done = False
        self._open_stream(cfg, name, "sub", "")

    def _open_stream(self, cfg: dict, name: str, stream: str, note: str) -> None:
        paths = cfg.get("paths") if isinstance(cfg.get("paths"), dict) else {}
        camera = RtspCamera(
            name=name,
            host=str(cfg.get("host") or "").strip(),
            username=str(cfg.get("username") or ""),
            password=str(cfg.get("password") or ""),
            port=int(cfg.get("port") or 554),
            stream=stream,
            path=str(paths.get(stream)) if paths.get(stream) else None,
        )
        self._camera = camera
        self._stream_try = stream
        self._opened = False
        self._wait_secs = 0
        self._size_text = "—"
        self._view.set_hint(
            f"{note}\n正在连接…\n首帧通常需要 1–3 秒" if note else "正在连接…\n首帧通常需要 1–3 秒"
        )
        self._set_status(f"正在连接 {camera.masked_url}", "idle")
        self._show_retry(False)
        self._wait_timer.start()

        token = self._token
        probe = _PortProbe(camera.host, camera.port, self)
        probe.done.connect(lambda ok, tk=token: self._on_port_checked(tk, ok))
        probe.finished.connect(probe.deleteLater)
        self._probe = probe
        probe.start()

    def _on_wait_tick(self) -> None:
        """等首帧期间每秒报一次，让用户知道程序还在干活。"""
        if self._opened:
            self._wait_timer.stop()
            return
        camera = self._camera
        if camera is None:
            self._wait_timer.stop()
            return
        self._wait_secs += 1
        if self._wait_secs >= 12:
            self._wait_timer.stop()
            self._view.set_hint(
                "打开超时（12 秒）\n"
                "这台摄像头的码流可能被手机 App / 主界面 / 多路同屏占满了\n"
                "点「重试」再试一次，或者先在别处停掉这一路"
            )
            self._show_retry(True)
            self._set_status("打开超时：连接数可能已满", "warn")
            return
        self._set_status(
            f"正在连接 {camera.masked_url} · {self._wait_secs}s", "idle"
        )

    def stop(self) -> None:
        self._token += 1        # 在途的端口探测结果一律作废
        self._probe = None
        self._wait_timer.stop()
        self._opened = False
        # 先停声音：画面收起来了声音还在响会很怪
        self._audio.stop()
        self._refresh_audio_icon()
        grabber = self._grabber
        self._grabber = None
        if grabber is None:
            return
        grabber.stop()
        # cv2 的 read() 可能正卡在网络等待里，等不到就放弃，别给关闭动作拖后腿
        if not grabber.wait(2000):
            grabber.terminate()
            grabber.wait(500)
        grabber.deleteLater()

    def _on_port_checked(self, token: int, ok: bool) -> None:
        if token != self._token:
            return
        self._probe = None
        camera = self._camera
        if camera is None:
            return
        if not ok:
            self._wait_timer.stop()
            self._view.set_hint(
                f"连不上 {camera.host}:{camera.port}\n"
                "确认 IP 没写错、摄像头与电脑接在同一路由器"
            )
            self._set_status("端口不通，检查 IP 与局域网", "error")
            self._show_retry(True)
            return

        grabber = FrameGrabber(camera.rtsp_url, self)
        grabber.frame_ready.connect(self._on_frame)
        grabber.opened.connect(self._on_opened)
        grabber.failed.connect(self._on_failed)
        self._grabber = grabber
        grabber.start()

    def _on_opened(self, width: int, height: int) -> None:
        self._opened = True
        self._wait_timer.stop()
        self._size_text = f"{width}×{height}" if width and height else "未知分辨率"
        self._set_status(f"在线 · {self._size_text}", "ok")
        self._fps_from = time.monotonic()
        self._frame_count = 0
        self._start_audio()

    def _on_failed(self, message: str) -> None:
        self._wait_timer.stop()
        self._audio.stop()
        self._refresh_audio_icon()

        # 子码流没开起来（老机型 / 关掉了子码流）：回退主码流再试一次
        target = self.current() or {}
        cfg = target.get("config") or {}
        want = str(cfg.get("stream") or "sub")
        if self._stream_try == "sub" and not self._fallback_done and want != "sub":
            self._fallback_done = True
            self._open_stream(
                cfg, self._name_label.text(), "main", "子码流没打开，改用主码流再试…"
            )
            return

        self._view.set_hint(f"{message}\n\n检查后点「重试」")
        self._set_status(message, "error")
        self._show_retry(True)

    def _on_frame(self, image: QImage) -> None:
        self._view.set_image(image)
        self._frame_count += 1
        now = time.monotonic()
        elapsed = now - self._fps_from
        if elapsed >= 1.0:
            fps = self._frame_count / elapsed
            self._frame_count = 0
            self._fps_from = now
            self._set_status(f"在线 · {fps:.0f} fps · {self._size_text}", "ok")

    # ==================================================================
    # 交互
    # ==================================================================
    def _step(self, delta: int) -> None:
        if len(self._targets) < 2:
            return
        self._index = (self._index + delta) % len(self._targets)
        self.start()
        target = self.current()
        if target is not None:
            # 切台就记住：下次点开挂件的相机按钮应该还是这台
            self.target_changed.emit(str(target.get("key")))

    def _on_configure(self) -> None:
        target = self.current()
        if target is not None:
            self.configure_requested.emit(str(target.get("key") or ""))

    def _show_retry(self, visible: bool) -> None:
        self._retry.setVisible(bool(visible) and self.current() is not None)

    def _set_status(self, text: str, level: str = "idle") -> None:
        palette = theme().palette
        colour = {
            "ok": palette.ok,
            "warn": palette.warn,
            "error": palette.danger,
            "idle": palette.text_3,
        }.get(level, palette.text_3)
        self._dot.setStyleSheet(f"color: {colour}; font-size: 10px;")
        self._status.setText(text)

    def _bar_press(self, event) -> None:
        if event.button() != Qt.LeftButton:
            return
        self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        event.accept()

    def _bar_move(self, event) -> None:
        if self._drag_offset is None or not (event.buttons() & Qt.LeftButton):
            return
        self.move(event.globalPosition().toPoint() - self._drag_offset)
        event.accept()

    def _bar_release(self, event) -> None:
        self._drag_offset = None
        event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        # 是 Qt.Key_Escape，不是 Qt.Escape——后者在 PySide6 里不存在，
        # 按 ESC 会直接抛 AttributeError（Qt6 把按键常量收进了 Qt.Key 命名空间）
        if event.key() == Qt.Key_Escape:
            self.hide()
            return
        super().keyPressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        # 双击画面 = 要看细节 / 要调参数，交给完整窗口
        self._on_configure()
        event.accept()

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        super().hideEvent(event)
        self.stop()
        self.closed.emit()
