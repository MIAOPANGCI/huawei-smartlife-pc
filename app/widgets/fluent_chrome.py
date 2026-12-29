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
    """把窗口背景材质（solid / mica / acrylic）与通透度应用到 Fluent 窗口。"""
    material = normalize_material(material)
    strength = normalize_strength(strength, material)
    try:
        import fluentqt
    except Exception:  # noqa: BLE001 - 没有 FluentQt 就只用纯色
        return DEFAULT_MATERIAL
    effects = {
        "solid": fluentqt.BackdropEffect.Solid,
        "mica": fluentqt.BackdropEffect.Mica,
        "acrylic": fluentqt.BackdropEffect.Acrylic,
    }
    effect = effects[material]
    try:
        window.setBackdropEffect(effect)
    except Exception:  # noqa: BLE001 - 平台不支持时退回纯色
        try:
            window.setBackdropEffect(fluentqt.BackdropEffect.Solid)
        except Exception:  # noqa: BLE001
            pass
        material = DEFAULT_MATERIAL

    # 内容区底板与标题栏垫层跟着换透明度
    content = getattr(window, "_backdrop_widget", None)
    if content is not None and hasattr(content, "set_material"):
        content.set_material(material, strength)
    bar_layer = getattr(window, "_chrome_backdrop", None)
    if bar_layer is not None and hasattr(bar_layer, "set_material"):
        bar_layer.set_material(material, strength)
    global _CURRENT_MATERIAL, _CURRENT_STRENGTH
    _CURRENT_MATERIAL = material
    _CURRENT_STRENGTH = strength
    window._applied_material = material  # noqa: SLF001 - 读材质用
    window._applied_strength = strength  # noqa: SLF001
    return material
