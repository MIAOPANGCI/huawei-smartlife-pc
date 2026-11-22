"""验证摄像头音频：依赖检查、静音/音量状态、多路互斥。

播放在这里被换成假对象——真连摄像头会出声，不适合放进自检。
真实出声路径单独用一台摄像头手动验过（见提交说明）。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from PySide6.QtCore import QObject, Signal  # noqa: E402
from PySide6.QtGui import QImage  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.audio as audio_module  # noqa: E402
import app.dialogs.camera_wall as wall_module  # noqa: E402
from app.dialogs.camera_wall import CameraWall  # noqa: E402
from app.theme import set_theme  # noqa: E402

PASSES: list[str] = []
FAILS: list[str] = []


def check(label: str, ok: bool) -> None:
    (PASSES if ok else FAILS).append(label)
    print(("OK  " if ok else "FAIL") + " " + label)


class FakeAudio(QObject):
    """替身：只记状态，不碰声卡。"""

    failed = Signal(str)
    playing_changed = Signal(bool)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._playing = False
        self._muted = False
        self._volume = 1.0
        self.urls: list[str] = []

    @property
    def playing(self) -> bool:
        return self._playing

    @property
    def muted(self) -> bool:
        return self._muted

    @property
    def volume(self) -> float:
        return self._volume

    def play(self, url: str) -> None:
        self.urls.append(url)
        self._playing = True

    def stop(self) -> None:
        self._playing = False

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)

    def set_volume(self, volume: float) -> None:
        self._volume = float(volume)


class FakeGrabber(QObject):
    frame_ready = Signal(QImage)
    opened = Signal(int, int)
    failed = Signal(str)

    def __init__(self, url: str, parent=None) -> None:
        super().__init__(parent)
        self.url = url
        self.running = False

    def start(self) -> None:
        self.running = True

    def stop(self) -> None:
        self.running = False

    def wait(self, msecs: int = 0) -> bool:
        return True

    def isRunning(self) -> bool:          # noqa: N802 - 跟 QThread 同名
        return self.running

    def terminate(self) -> None:
        pass


def test_available() -> None:
    ok, reason = audio_module.available()
    check(f"依赖检查可用（{reason or '齐'}）", ok is True)


def test_state() -> None:
    audio = audio_module.CameraAudio()
    check("默认不静音", audio.muted is False)
    check("初始未播放", audio.playing is False)

    audio.set_volume(0.5)
    check("音量写进播放状态", abs(audio._state["volume"] - 0.5) < 1e-6)

    audio.set_muted(True)
    check("静音后音量为 0", audio._state["volume"] == 0.0)
    audio.set_volume(0.9)
    check("静音状态下调音量不会出声", audio._state["volume"] == 0.0)

    audio.set_muted(False)
    check("取消静音恢复原音量", abs(audio._state["volume"] - 0.9) < 1e-6)


def test_boost() -> None:
    """音量能往 1 以上推：摄像头麦克风普遍偏小声，只到 100% 不够用。"""
    import numpy as np

    audio = audio_module.CameraAudio()
    audio.set_volume(2.0)
    check("音量可以设到 200%（增益）", abs(audio.volume - 2.0) < 1e-6)
    check("增益写进播放状态", abs(audio._state["volume"] - 2.0) < 1e-6)

    audio.set_volume(99.0)
    check("超过上限被夹到 MAX_VOLUME", abs(audio.volume - audio_module.MAX_VOLUME) < 1e-6)
    check("上限够大（至少 2 倍）", audio_module.MAX_VOLUME >= 2.0)

    check("新开的一路沿用上次音量", abs(audio_module.CameraAudio().volume - audio_module.MAX_VOLUME) < 1e-6)
    audio_module.CameraAudio().set_volume(1.0)      # 复位，别影响后面的用例

    # 增益真的作用到采样上：一半幅度 ×2 应当翻倍，超出 16bit 的削到边界
    samples = np.array([100, -200, 30000, -32000], dtype=np.int16)
    scaled = audio_module._scale(samples.tobytes(), 2.0)
    got = list(np.frombuffer(scaled, dtype=np.int16))
    check("增益按倍数放大采样并削顶", got == [200, -400, 32767, -32768])
    check("音量 1.0 时原样返回", audio_module._scale(samples.tobytes(), 1.0) == samples.tobytes())

    # 静音不该把记住的音量改掉
    audio.set_muted(True)
    audio.set_volume(1.5)
    audio.set_muted(False)
    check("静音期间调的音量，取消静音后生效", abs(audio._state["volume"] - 1.5) < 1e-6)
    audio_module.CameraAudio().set_volume(1.0)


def test_volume_menu() -> None:
    """右键菜单的档位要和 audio 的上限对得上。"""
    import inspect

    from app.widgets.volume_menu import CHOICES, show_volume_menu, volume_label

    values = [value for _label, value in CHOICES]
    check("菜单里有 100% 档", any(abs(v - 1.0) < 1e-6 for v in values))
    check("菜单最高档等于 MAX_VOLUME", abs(max(values) - audio_module.MAX_VOLUME) < 1e-6)
    check("菜单档位递增", values == sorted(values))
    check("100% 不标增强", "增强" not in volume_label(1.0))
    check("150% 标出增强", "增强" in volume_label(1.5))

    # exec() 会开嵌套事件循环，菜单关掉后鼠标 grab 偶尔没还回去 ——
    # 表现就是"右键调完音量，再点喇叭没反应"。这条守住不许改回 exec。
    source = inspect.getsource(show_volume_menu)
    check("音量菜单用 popup 打开（不阻塞、不留 grab）",
          ".popup(" in source and ".exec(" not in source)


def test_bandpass() -> None:
    """窄带源上采样到 48k 会带镜像噪声，带通要把人声留下、把镜像压掉。"""
    import numpy as np

    from app.audio import _BandPassFilter

    filt = _BandPassFilter(high=3400)          # 8kHz G.711 的带宽上限
    if not filt.enabled:
        check("带通滤波（缺 numpy，跳过）", True)
        return

    rate = 48000

    def peak_at(freq: float) -> float:
        t = np.arange(rate, dtype=np.float32) / rate
        mono = (np.sin(2 * np.pi * freq * t) * 8000).astype(np.int16)
        stereo = np.empty(mono.size * 2, dtype=np.int16)
        stereo[0::2] = mono
        stereo[1::2] = mono
        out = np.frombuffer(filt.process(stereo.tobytes()), dtype=np.int16)[0::2]
        tail = out[len(out) // 2 :]            # 跳过启动瞬态
        return float(np.abs(tail.astype(np.int32)).max())

    check("1kHz 人声频段基本无衰减", peak_at(1000) > 7000)
    check("10kHz 镜像噪声被压下去", peak_at(10000) < 800)


def test_dialog_starts_audio(app: QApplication) -> None:
    """单台画面窗连上后要真的把音频开起来，而且不能抛异常。

    这条路径上曾经挂了 `self._camera` 的笔误：opened 信号一触发就
    AttributeError，被全局异常钩子弹成模态「程序出错」框——框还常压在画面窗
    后面，用户看到的就是"连上以后界面点不动"。所以既要测不抛，也要测真开了。
    """
    import app.dialogs.camera_dialog as cd

    original_audio = cd.audio_module.CameraAudio
    original_available = cd.audio_module.available
    cd.audio_module.CameraAudio = FakeAudio
    cd.audio_module.available = lambda: (True, "")
    try:
        dialog = cd.CameraDialog(
            None, {"host": "192.0.2.11", "username": "u", "password": "p"},
            None, manual_name="测试", manual_key="t",
        )
        dialog.show()
        app.processEvents()

        errors: list[Exception] = []
        try:
            dialog._on_opened(1920, 1080)      # 模拟首帧到达
        except Exception as error:  # noqa: BLE001 - 就是要捕获它
            errors.append(error)
        check("连上画面后 _on_opened 不抛异常", not errors)
        check("连上画面后自动开了声音", bool(dialog._audio.urls))
        dialog._audio.stop()
        dialog.close()
    finally:
        cd.audio_module.CameraAudio = original_audio
        cd.audio_module.available = original_available


def test_jitter_buffer() -> None:
    """回调式播放的缓冲：攒不够就补静音，断档绝不重播旧数据（那是爆音）。

    实测这路音频是成批到达的（P99 间隔 130ms、最大 215ms），直接往声卡灌就会
    一顿一顿。所以改成声卡回调取数据 + 预缓冲，这几个边界必须对。
    """
    worker = audio_module._AudioWorker("rtsp://x", {"stop": False, "volume": 1.0})
    frames = 256
    need = frames * audio_module.CHANNELS * 2

    # 1. 预缓冲没攒够：给静音，而且不能消耗缓冲（否则永远攒不够）
    half = worker._preroll // 2
    worker._buffer.extend(b"\x01" * half)
    out = bytearray(need)
    worker._callback(out, frames, None, None)
    check("预缓冲不足时输出静音", set(out) == {0})
    check("预缓冲不足时不动缓冲", len(worker._buffer) == half)

    # 2. 攒够了就正常出数据（清掉上一步的 0x01，只留 0x02 便于判断）
    worker._buffer.clear()
    worker._buffer.extend(b"\x02" * worker._preroll)
    worker._callback(out, frames, None, None)
    check("攒够预缓冲后输出真实数据", bytes(out) == b"\x02" * need)
    check("只取走本次需要的量", len(worker._buffer) == worker._preroll - need)

    # 3. 供给断档：前半段给数据、后半段补静音，不能重播上一块
    worker._buffer.clear()
    worker._buffer.extend(b"\x03" * (need // 2))
    worker._callback(out, frames, None, None)
    check("断档时前半段照常播", bytes(out[:need // 2]) == b"\x03" * (need // 2))
    check("断档时后半段补静音", set(out[need // 2:]) == {0})
    check("断档后缓冲清空", len(worker._buffer) == 0)

    # 4. 延迟有上限：积压超过 MAX_BUFFER_SECONDS 就丢最旧的
    check("积压上限在 1 秒以内（延迟不能太大）", audio_module.MAX_BUFFER_SECONDS <= 1.0)
    check("预缓冲小于积压上限", audio_module.PREROLL_SECONDS < audio_module.MAX_BUFFER_SECONDS)
    check("积压上限扛得住实测最大抖动 215ms", audio_module.MAX_BUFFER_SECONDS > 0.215 * 2)


def test_wall_exclusive(app: QApplication) -> None:
    wall_module.FrameGrabber = FakeGrabber          # type: ignore[assignment]
    wall_module.audio_module.CameraAudio = FakeAudio  # type: ignore[assignment]

    targets = [
        {"key": "a", "name": "门口", "config": {"host": "192.0.2.11"}},
        {"key": "b", "name": "院子", "config": {"host": "192.0.2.12"}},
    ]
    wall = CameraWall(targets, ["a", "b"])
    wall.show()
    app.processEvents()

    check("同屏默认全部静音", all(not tile.audio_on for tile in wall._tiles.values()))

    wall._on_tile_audio("a")
    check("点喇叭后这一路出声", wall._tiles["a"].audio_on)
    check("其它几路仍然静音", not wall._tiles["b"].audio_on)
    check("记住了当前出声的是哪一格", wall._audio_key == "a")

    wall._on_tile_audio("b")
    check("切到另一格时前一路自动关闭", not wall._tiles["a"].audio_on)
    check("新的一格开始出声", wall._tiles["b"].audio_on)
    check("当前出声的换成了 b", wall._audio_key == "b")

    wall._on_tile_audio("b")
    check("再点一次关掉", not wall._tiles["b"].audio_on)
    check("关掉后没有出声的格子", wall._audio_key == "")

    wall._on_tile_audio("a")
    wall._remove("a")
    check("删掉正在出声的格子会清空记录", wall._audio_key == "")

    wall._on_tile_audio("b")
    wall.stop_all()
    check("stop_all 之后全部静音", all(not tile.audio_on for tile in wall._tiles.values()))

    wall.close()


def main() -> int:
    app = QApplication.instance() or QApplication(sys.argv)
    app.setStyle("Fusion")
    set_theme("dark", "华为红")

    test_available()
    test_state()
    test_boost()
    test_volume_menu()
    test_bandpass()
    test_jitter_buffer()
    test_dialog_starts_audio(app)
    test_wall_exclusive(app)

    print()
    print(f"通过 {len(PASSES)} / {len(PASSES) + len(FAILS)}")
    if FAILS:
        print("失败：" + "、".join(FAILS))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
