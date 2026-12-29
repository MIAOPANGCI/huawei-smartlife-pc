"""Fluent Window 的外观加固 + 窗口材质（纯色 / 云母 / 亚克力）。

**加固**：点击设备卡片打开详情窗时，主界面原本会整体亮一档（#202020 → #282828）。
原因是 fluentqt.Window 在窗口失活时会把标题栏与内容区底层刷成一档更亮的灰，
而我们的内容区是透明的、底色全靠底层，于是整窗跟着变亮。现在：
- 内容区用 ``WindowBackdrop`` 自绘一层主题底色；
- 标题栏在 fluentqt 自己的标题栏底下垫一层 ``_TitleBarBackdrop``
  （鼠标事件穿透：``WA_TransparentForMouseEvents``，不影响拖动和系统按钮）。

**窗口材质**：在内容区底色上留出透明度，把 FluentQt 的 DWM 背景
（Solid / Mica 云母 / Acrylic 亚克力）透出来。云母、亚克力的透明度别给太大：
系统在窗口失活时会退回一档浅灰，叠得太多就会重现"整窗提亮"。
"""

from __future__ import annotations

import ctypes
import weakref
from ctypes import wintypes

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QWidget

from ..theme import theme

MATERIALS: tuple[tuple[str, str], ...] = (
    ("solid", "纯色"),
    ("mica", "云母"),
    ("acrylic", "亚克力"),
)
DEFAULT_MATERIAL = "solid"

# 材质的默认「通透度」（0=纯色底板，越大越能透出系统材质）。
# 默认值别给太高：系统在窗口失活时会退回一档浅灰底，叠得太多就会重现
# "点开详情整窗提亮"。
DEFAULT_STRENGTH: dict[str, int] = {
    "solid": 0,
    "mica": 50,
    "acrylic": 20,
}
# 通透度上限：100 等于底板完全透明，亮色壁纸上可能影响文字对比度，留一点底
MAX_STRENGTH = 90


# 当前生效的窗口材质（设备卡片等需要知道是否处在毛玻璃模式下来决定用半透明底）
_CURRENT_MATERIAL = DEFAULT_MATERIAL
_CURRENT_STRENGTH = 0


def material_active() -> bool:
    return _CURRENT_MATERIAL != "solid"


def current_material_state() -> tuple[str, int]:
    return _CURRENT_MATERIAL, _CURRENT_STRENGTH


def panel_color(color_str: str) -> QColor:
    """弹窗 / 面板底色：纯色材质下不透明；云母/亚克力下按通透度留出透明，
    让 DWM 的系统毛玻璃从后面透上来。"""
    color = QColor(color_str)
    material, strength = current_material_state()
    if material == "solid":
        return color
    color.setAlphaF(1.0 - normalize_strength(strength, material) / 100.0)
    return color


# 已经套过材质（或待跟随切换）的浮动窗口；用弱引用避免拦住关闭回收
_MATERIAL_WINDOWS: "weakref.WeakSet" = weakref.WeakSet()


class _AccentPolicy(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint),
        ("AnimationId", ctypes.c_int),
    ]


class _CompositionAttrData(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def prepare_floating_surface(window) -> None:
    """浮动顶层窗的窗口表面：分层透明窗口（``WA_TranslucentBackground``）。

    设置窗、挂件、托盘面板、画面浮层都是无边框顶层窗，靠每像素透明画出
    抗锯齿圆角。系统毛玻璃走 ``_dwm_apply_backdrop`` 的 WCA 亚克力，底色
    透明度由 ``panel_color`` 按通透度算，与主界面保持一致。
    """
    window.setAttribute(Qt.WA_TranslucentBackground, True)
    window.setAutoFillBackground(False)


def _set_rounded_window_corners(hwnd: int, rounded: bool) -> None:
    """让 DWM 把整个窗口外轮廓裁成圆角（Windows 11 起支持）。

    亚克力 / 云母的模糊底铺满整个窗口矩形，面板自绘圆角挡不住四个角，
    所以靠 ``DWMWA_WINDOW_CORNER_PREFERENCE`` 裁剪，边缘还带抗锯齿。
    """
    try:
        preference = ctypes.c_int(2 if rounded else 0)  # 2 = DWMWCP_ROUND
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd),
            33,  # DWMWA_WINDOW_CORNER_PREFERENCE
            ctypes.byref(preference),
            ctypes.sizeof(preference),
        )
    except Exception:  # noqa: BLE001 - Win10 / 非 Windows 没有这个属性
        pass


def _dwm_apply_backdrop(window, material: str) -> None:
    """普通顶层窗（弹窗 / 托盘面板 / 挂件）的系统毛玻璃。

    这些窗口是 Qt 的 layered 透明窗，``DWMWA_SYSTEMBACKDROP_TYPE`` 对它们
    不生效（实测只得到均匀灰底），所以走 Windows 的
    ``SetWindowCompositionAttribute``（ACCENT_ENABLE_ACRYLICBLURBEHIND）：
    真正的后台模糊 + 一层主题色色调。失败时再退回 DWM 属性。
    """
    try:
        hwnd = int(window.winId())
    except Exception:  # noqa: BLE001
        return
    if hwnd <= 0:
        return
    # 有材质时把窗口外轮廓裁圆，否则四角会漏出方形尖角
    _set_rounded_window_corners(hwnd, material != "solid")
    try:
        palette = theme().palette
        base = QColor(palette.window_bg)
        policy = _AccentPolicy()
        if material == "solid":
            policy.AccentState = 0          # ACCENT_DISABLED
            policy.AccentFlags = 0
            policy.GradientColor = 0
        else:
            # 色调跟着主题底色走（深色模式压暗、浅色模式提亮），alpha 别太大，
            # 否则会把背景模糊糊死、看起来又变回不透明的纯色
            tint_alpha = 70 if material == "mica" else 110
            policy.AccentState = 4          # ACCENT_ENABLE_ACRYLICBLURBEHIND
            policy.AccentFlags = 2
            policy.GradientColor = (
                (tint_alpha << 24)
                | (base.blue() << 16)
                | (base.green() << 8)
                | base.red()
            )                               # 注意是 ABGR
        data = _CompositionAttrData(
            19,                             # WCA_ACCENT_POLICY
            ctypes.cast(ctypes.pointer(policy), ctypes.c_void_p),
            ctypes.sizeof(policy),
        )
        ok = ctypes.windll.user32.SetWindowCompositionAttribute(
            wintypes.HWND(hwnd), ctypes.byref(data)
        )
        if ok:
            return
    except Exception:  # noqa: BLE001 - 旧系统 / 非 Windows
        pass
    try:
        kind = {"solid": 1, "mica": 2, "acrylic": 3}.get(material, 1)
        value = ctypes.c_int(kind)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            wintypes.HWND(hwnd), 38, ctypes.byref(value), ctypes.sizeof(value)
        )
    except Exception:  # noqa: BLE001
        pass


def adopt_window_material(window) -> None:
    """窗口显示时套用当前全局材质并登记，之后切换材质会被同步刷新。"""
    material, strength = current_material_state()
    apply_window_material(window, material, strength)


def refresh_material_windows() -> None:
    """材质或通透度变了：刷新所有登记在册的浮动窗口。"""
    material, strength = current_material_state()
    for window in list(_MATERIAL_WINDOWS):
        try:
            if window is None:
                continue
            apply_window_material(window, material, strength)
            # 卡片这类半透明自绘子控件也要重画，否则切材质后仍留着旧底色
            for child in window.findChildren(QWidget):
                try:
                    child.update()
                except Exception:  # noqa: BLE001
                    pass
        except Exception:  # noqa: BLE001 - 已销毁的对象跳过
            continue


def normalize_material(name: str | None) -> str:
    text = str(name or "").strip().lower()
    return text if text in DEFAULT_STRENGTH else DEFAULT_MATERIAL


def normalize_strength(value, material: str) -> int:
    """通透度（0~MAX_STRENGTH）；None / 非法值用该材质的默认值。"""
    material = normalize_material(material)
    if material == "solid":
        return 0
    if value is None:
        return DEFAULT_STRENGTH[material]
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return DEFAULT_STRENGTH[material]
    return max(0, min(MAX_STRENGTH, number))


def _fill_backdrop(widget: QWidget, material: str, strength: int = 0) -> None:
    palette = theme().palette
    color = QColor(palette.window_bg)
    color.setAlphaF(1.0 - normalize_strength(strength, material) / 100.0)
    painter = QPainter(widget)
    painter.fillRect(widget.rect(), color)
    painter.end()


class WindowBackdrop(QWidget):
    """Fluent 窗口内容区的底色层（材质为纯色时完全不透明，失活也不变色）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._material = DEFAULT_MATERIAL
        self._strength = 0
        self.setAttribute(Qt.WA_NoSystemBackground, True)

    def set_material(self, material: str, strength: int | None = None) -> None:
        self._material = normalize_material(material)
        self._strength = normalize_strength(strength, self._material)
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        _fill_backdrop(self, self._material, self._strength)


class _TitleBarBackdrop(QWidget):
    """垫在 fluentqt 标题栏最底层的底色层。

    标题栏的拖动 / 双击最大化由 fluentqt 的 TitleBar 自己处理，这里必须
    对鼠标完全透明，否则会把事件拦下来。
    """

    def __init__(self, bar: QWidget) -> None:
        super().__init__(bar)
        self._bar = bar
        self._material = DEFAULT_MATERIAL
        self._strength = 0
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        bar.installEventFilter(self)

    def set_material(self, material: str, strength: int | None = None) -> None:
        self._material = normalize_material(material)
        self._strength = normalize_strength(strength, self._material)
        self.update()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._bar and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self.setGeometry(self._bar.rect())
        return False

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        _fill_backdrop(self, self._material, self._strength)


def install_titlebar_backdrop(window) -> QWidget | None:
    """给 fluentqt.Window 的标题栏垫一层主题底色，返回该层（持有引用用）。"""
    try:
        bar = window.titleBar()
    except Exception:  # noqa: BLE001 - 非 Fluent 窗口
        return None
    if bar is None:
        return None
    layer = _TitleBarBackdrop(bar)
    layer.setGeometry(bar.rect())
    layer.lower()
    return layer


def apply_window_material(window, material: str, strength: int | None = None) -> str:
    """把窗口背景材质（solid / mica / acrylic）与通透度应用到任意顶层窗口。

    - ``fluentqt.Window``：走它的 ``setBackdropEffect`` + 内容区/标题栏底板；
    - 普通无边框透明窗口（设置、摄像头、托盘面板、挂件……）：走 DWM 属性
      ``DWMWA_SYSTEMBACKDROP_TYPE``，界面自绘的底色由 ``panel_color`` 留透明度。
    """
    material = normalize_material(material)
    strength = normalize_strength(strength, material)

    global _CURRENT_MATERIAL, _CURRENT_STRENGTH
    _CURRENT_MATERIAL = material
    _CURRENT_STRENGTH = strength

    if hasattr(window, "setBackdropEffect"):
        try:
            import fluentqt

            effects = {
                "solid": fluentqt.BackdropEffect.Solid,
                "mica": fluentqt.BackdropEffect.Mica,
                "acrylic": fluentqt.BackdropEffect.Acrylic,
            }
            try:
                window.setBackdropEffect(effects[material])
            except Exception:  # noqa: BLE001 - 平台不支持时退回纯色
                try:
                    window.setBackdropEffect(fluentqt.BackdropEffect.Solid)
                except Exception:  # noqa: BLE001
                    pass
                material = DEFAULT_MATERIAL
                _CURRENT_MATERIAL = material
        except Exception:  # noqa: BLE001
            material = DEFAULT_MATERIAL
            _CURRENT_MATERIAL = material

        content = getattr(window, "_backdrop_widget", None)
        if content is not None and hasattr(content, "set_material"):
            content.set_material(material, strength)
        bar_layer = getattr(window, "_chrome_backdrop", None)
        if bar_layer is not None and hasattr(bar_layer, "set_material"):
            bar_layer.set_material(material, strength)
    else:
        _dwm_apply_backdrop(window, material)
        try:
            window.update()
        except Exception:  # noqa: BLE001
            pass

    try:
        _MATERIAL_WINDOWS.add(window)
    except TypeError:
        pass
    try:
        window._applied_material = material  # noqa: SLF001 - 读材质用
        window._applied_strength = strength  # noqa: SLF001
    except Exception:  # noqa: BLE001
        pass
    return material
