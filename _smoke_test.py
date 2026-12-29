"""无头自检：不联网、不弹窗，验证 UI 构建与关键交互链路。

运行：
    set QT_QPA_PLATFORM=offscreen
    python _smoke_test.py

覆盖：登录页 → 看板切换、卡片网格与流式布局不越界、设备详情弹窗、
属性控件生成、命令下发参数、遥测合并、主题与主题色切换、场景渲染、
搜索过滤、状态面板联动。
"""

from __future__ import annotations

import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import device_spec, dispatch  # noqa: E402
from app.controller import AppController  # noqa: E402
from app.main_window import MainWindow  # noqa: E402
from app.theme import set_theme, theme  # noqa: E402
from huawei_smartlife.models import (  # noqa: E402
    Device,
    DiscoverySnapshot,
    Home,
    Scene,
    ServiceState,
)

PASSED: list[str] = []


def check(name: str, condition: bool) -> None:
    if not condition:
        print(f"FAILED: {name}")
        raise SystemExit(1)
    PASSED.append(name)
    print(f"OK: {name}")


def build_fake_snapshot() -> DiscoverySnapshot:
    """构造贴近真实的设备集合：开关、多开关、只读统计、无开关设备。"""
    homes = (
        Home(home_id="h1", name="我的家"),
        Home(home_id="h2", name="父母家"),
    )
    devices = [
        Device(
            home_id="h1",
            dev_id="dev-light",
            name="客厅灯",
            room_name="客厅",
            online=True,
            model="HL-100",
            services={
                "switch": ServiceState(sid="switch", data={"on": 1}),
                "brightness": ServiceState(
                    sid="brightness", data={"brightness": 60, "min": 1, "max": 100}
                ),
            },
        ),
        Device(
            home_id="h1",
            dev_id="dev-heater",
            name="热水器",
            room_name="卫生间",
            online=True,
            services={
                "indicator": ServiceState(sid="indicator", data={"on": 0}),
                "switch": ServiceState(sid="switch", data={"on": 0}),
                "temperature": ServiceState(sid="temperature", data={"temperature": 48}),
            },
        ),
        Device(
            home_id="h1",
            dev_id="dev-socket",
            name="室外充电插座",
            room_name="室外",
            online=False,
            services={
                "switch": ServiceState(sid="switch", data={"on": 1}),
                "powerElectricity": ServiceState(
                    sid="powerElectricity",
                    data={"TotalElectricity": 403977, "power": 20},
                ),
            },
        ),
        Device(
            home_id="h2",
            dev_id="dev-ac",
            name="壁挂式空调",
            room_name="主卧",
            online=True,
            services={
                "airconditioner": ServiceState(
                    sid="airconditioner",
                    data={"on": 0, "targetTemp": 26, "min": 16, "max": 30},
                )
            },
        ),
        Device(
            home_id="h2",
            dev_id="dev-watch",
            name="HUAWEI WATCH FIT 3",
            room_name="",
            online=None,
            services={"battery": ServiceState(sid="battery", data={"battery": 82})},
        ),
    ]
    return DiscoverySnapshot(homes=homes, devices=tuple(devices))


def main() -> int:
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    set_theme("dark", "华为红")
    dispatch.attach()

    # ---- 0. 控制器（屏蔽所有网络调用）----
    controller = AppController()
    controller.restore_session = lambda: False
    controller.refresh = lambda: None
    controller.connect_mqtt = lambda: None
    controller.load_scenes = lambda: None

    # ---- 1. 数据层 ----
    store = controller.store
    snapshot = build_fake_snapshot()
    store.replace_snapshot(snapshot)
    check("快照载入设备数", store.total == 5)
    check("家庭统计", len(store.homes_with_counts()) == 2)

    # 主开关识别：不能选中 indicator
    heater = store.get("dev-heater")
    found = device_spec.find_switch_service(heater)
    check("多开关设备选主电源", found is not None and found[0] == "switch")

    # 统计服务不当作开关
    socket = store.get("dev-socket")
    check("统计服务功率不当开关", device_spec.find_switch_service(socket)[0] == "switch")

    # 只读服务属性全部只读
    specs = device_spec.build_service_specs(socket)
    electricity = next(s for s in specs if s.sid == "powerElectricity")
    check("电量统计服务整体只读", electricity.readonly is True)

    # 遥测合并
    changed = store.apply_telemetry(
        {"body": {"devId": "dev-ac", "services": [{"sid": "airconditioner", "data": {"on": 1}}]}}
    )
    check("遥测合并生效", changed is not None and changed[1] is True)
    check("遥测值写入设备", store.get("dev-ac").services["airconditioner"].data["on"] == 1)

    # ---- 2. 窗口 ----
    window = MainWindow(controller)
    window.resize(1280, 860)
    window.show()
    app.processEvents()
    check("启动停在登录页", window._stack.currentWidget() is window.login_page)

    # ---- 3. 登录成功 → 看板 ----
    window._on_login_succeeded("138****0000")
    window.dashboard.rebuild_cards()
    window.dashboard.reload_homes()
    app.processEvents()
    check("切换到看板", window._stack.currentWidget() is window.dashboard)
    check("卡片数量与设备一致", len(window.dashboard._cards) == 5)

    # 流式布局不越界
    from app.pages.dashboard_page import FlowContainer
    from app.widgets.device_card import DeviceCard

    overflow = []
    for container in window.dashboard.findChildren(FlowContainer):
        for card in container.findChildren(DeviceCard):
            if card.geometry().right() > container.width() + 1:
                overflow.append(card.geometry())
    check("卡片不超出容器宽度", not overflow)

    # ---- 4. 顶部区域（Tab / 胶囊 / 统计）----
    check("Tab 含场景与全部", {"scenes", "all"} <= set(window.dashboard._tab_buttons))
    check("Tab 含家庭", "home:h1" in window.dashboard._tab_buttons)
    check("标题旁统计正确", "5 台设备" in window.dashboard._summary.text())
    check("统计胶囊已生成", window.dashboard._chip_box.count() >= 2)

    window.dashboard.select_device("dev-heater")
    check(
        "选中态标记到卡片",
        window.dashboard._cards["dev-heater"].property("selected") == "true",
    )

    window._open_device("dev-heater")
    dialog = window._device_dialog
    check("详情弹窗创建", dialog is not None and dialog.isVisible())
    check("详情弹窗指向正确设备", dialog.dev_id == "dev-heater")
    check(
        "详情窗嵌在主窗口内（不另起顶层窗，主窗口材质不失活）",
        dialog.isWindow() is False and dialog.parentWidget() is window._backdrop_widget,
    )
    # 主开关存在
    check("详情弹窗识别主开关", dialog._power_box.isVisible() is not False)

    # ---- 5. 命令下发 ----
    captured: list[tuple] = []
    dialog.command_requested.disconnect()
    dialog.command_requested.connect(lambda *args: captured.append(args))
    dialog._on_power_toggled(True)
    check(
        "开关命令参数正确",
        bool(captured) and captured[-1][1] == "switch" and captured[-1][2] == {"on": 1},
    )

    # 通用命令面板 JSON 校验
    dialog._on_advanced_toggled(True)
    dialog._data_edit.setText("{not json}")
    dialog._on_send_command()
    check("非法 JSON 被拦截", "JSON" in dialog._hint.text())
    dialog._data_edit.setText('{"on": 0}')
    dialog._on_send_command()
    check("合法 JSON 正常下发", captured[-1][2] == {"on": 0})

    # ---- 5.1 窗口缩小时详情窗不能探出主窗口内容区 ----
    from app.widgets import motion

    was_motion = motion.enabled()
    motion.set_enabled(False)
    try:
        window.resize(1080, 700)
        app.processEvents()
        dialog.resize(560, 1200)
        dialog.move(200, 200)
        dialog._keep_inside_parent()
        app.processEvents()
        host = dialog.parentWidget()
        geo = dialog.geometry()
        check(
            "窗口缩小时详情窗不越出内容区",
            geo.left() >= 0
            and geo.top() >= 0
            and geo.right() < host.width()
            and geo.bottom() < host.height(),
        )
    finally:
        window.resize(1280, 860)
        motion.set_enabled(was_motion)
        app.processEvents()

    # ---- 5.2 桌面挂件 / 托盘面板的紧凑卡片跟随窗口材质 ----
    from PySide6.QtWidgets import QWidget as _ProbeWidget
    from app.widgets import fluent_chrome
    from app.widgets.mini_card import MiniDeviceCard

    material_probe = _ProbeWidget()
    mini_card = MiniDeviceCard(controller.store.get("dev-heater"))
    fluent_chrome.apply_window_material(material_probe, "acrylic", 90)
    glass_alpha = mini_card._card_colors()[0].alpha()
    prior_mode = theme().mode
    theme().set_mode("light")
    light_panel_alpha = fluent_chrome.panel_color(theme().palette.bg_elev).alpha()
    light_card_alpha = mini_card._card_colors()[0].alpha()
    theme().set_mode(prior_mode)
    check("浅色材质通透度不被压上限", light_panel_alpha <= 40)
    check("浅色材质紧凑卡片为半透明", 100 <= light_card_alpha <= 190)
    fluent_chrome.apply_window_material(material_probe, "solid", 0)
    solid_alpha = mini_card._card_colors()[0].alpha()
    check("材质模式下紧凑卡片为半透明玻璃底", glass_alpha < 80)
    check("纯色模式下紧凑卡片保持不透明", solid_alpha == 255)
    mini_card.deleteLater()
    material_probe.deleteLater()

    # ---- 6. 主题切换 ----
    window._toggle_theme()
    check("切换到浅色", theme().mode == "light")
    check("QSS 已应用", "QMainWindow" in app.styleSheet())
    window._set_accent("蔚  蓝")
    check("主题色切换", theme().accent_name == "蔚  蓝")

    # 应用 / 任务栏 / 托盘图标都跟着主题色换
    def _icon_color(icon) -> str:
        return icon.pixmap(64, 64).toImage().pixelColor(12, 32).name()

    blue = theme().accent_color.lower()
    check("窗口图标跟随主题色", _icon_color(window.windowIcon()) == blue)
    check("应用级图标跟随主题色", _icon_color(app.windowIcon()) == blue)
    check("托盘图标跟随主题色", _icon_color(window.tray.icon) == blue)

    # 提示框不能再是 FluentQt 按钮继承来的黑底，必须走主题表面色
    from app.widgets.tooltips import tooltip_qss

    tip_qss = tooltip_qss()
    check(
        "提示框使用主题表面色（不是黑底）",
        theme().palette.surface_3 in tip_qss and theme().palette.text in tip_qss,
    )

    # 只读数值在遥测刷新后仍要带单位（mA / V / kW·h）
    from app.dialogs.device_dialog import DeviceDialog

    socket_dev = controller.store.get("dev-socket")
    socket_data = socket_dev.services["powerElectricity"].data
    socket_data.update({"current": 2805, "voltage": 221})
    value_dialog = DeviceDialog(socket_dev, show_advanced=True)
    before = {p.key: w.text() for p, w in value_dialog._rows if hasattr(w, "text")}
    socket_data.update({"current": 1234, "voltage": 220})
    value_dialog.reload(socket_dev)
    after = {p.key: w.text() for p, w in value_dialog._rows if hasattr(w, "text")}
    check(
        "只读数值首次带单位",
        before.get("current") == "2,805mA" and before.get("voltage") == "221V",
    )
    check(
        "只读数值刷新后仍带单位",
        after.get("current") == "1,234mA" and after.get("voltage") == "220V",
    )
    value_dialog.deleteLater()
    socket_data.pop("current", None)
    socket_data.pop("voltage", None)
    window._toggle_theme()
    check("切回深色", theme().mode == "dark")
    window._set_accent("华为红")

    # ---- 7. 场景 ----
    scenes = [Scene(scene_id="s1", name="回家模式", home_id="h1")]
    window.dashboard._apply_view(window.dashboard.VIEW_SCENES)
    window.dashboard.show_scenes(scenes)
    app.processEvents()
    check("场景卡片渲染", window.dashboard._scene_container.flow.count() == 1)

    # ---- 8. 搜索过滤 ----
    window.dashboard._on_search_changed("灯")
    window.dashboard.rebuild_cards()
    check("搜索过滤生效", len(window.dashboard._cards) == 1)
    window.dashboard._on_search_changed("")
    window.dashboard.rebuild_cards()
    check("清空搜索恢复", len(window.dashboard._cards) == 5)

    # ---- 9. 家庭筛选 ----
    window.dashboard._apply_filter("home:h1")
    check("家庭筛选生效", len(window.dashboard._cards) == 3)
    check("筛选后 Tab 同步", window.dashboard._tab_buttons["home:h1"].isChecked())
    window.dashboard._apply_filter(None)
    check("回到全部设备", len(window.dashboard._cards) == 5)
    window.dashboard._apply_filter("other")
    check("其他设备分组可用", len(window.dashboard._cards) == 0)

    # ---- 10. 弹窗去重 ----
    window._open_device("dev-light")
    check("切换设备不残留旧弹窗", window._device_dialog.dev_id == "dev-light")
    first = window._device_dialog
    window._open_device("dev-light")
    check("同设备不重复创建", window._device_dialog is first)

    first.close()
    app.processEvents()
    check("弹窗关闭后引用清空", window._device_dialog is None)

    # ---- 11. 窗口圆角 ----
    check("窗口使用 Fluent 外壳（自绘标题栏与圆角）", bool(window.customWindowChromeEnabled()))
    shot = window.grab().toImage()
    check("窗口可正常抓取", (not shot.isNull()) and shot.width() == window.width())
    check("窗口标题栏已挂上内容", window.title_bar.parentWidget() is not None)

    window._sync_window_corners(True)
    check("最大化时取消圆角", window.centralWidget().property("winMaximized") == "true")
    check("标题栏同步取消圆角", window.title_bar.property("winMaximized") == "true")
    window._sync_window_corners(False)
    check("还原后恢复圆角", window.centralWidget().property("winMaximized") == "false")

    # ---- 12. 启动时默认分类 ----
    window._save_settings = lambda: None          # 不污染真实配置文件
    window._set_startup_view("scenes")
    check("记住启动分类", window._settings.get("startup_view") == "scenes")
    window.dashboard.show_view("logs")
    check("切换到日志视图", window.dashboard._stack_widget.currentIndex() == window.dashboard.VIEW_LOGS)
    window.dashboard.show_view("home:h1")
    check("可定位到指定家庭", window.dashboard._filter == "home:h1")
    window.dashboard.show_view("home:不存在的家庭")
    check("家庭失效回退全部", window.dashboard._filter is None)
    window.dashboard.show_view("all")
    check("回到全部设备", window.dashboard._filter is None)

    # ---- 13. 托盘面板与桌面挂件 ----
    panel = window.tray_panel
    panel._layout_mode = "grid"          # 真实配置里可能存的是单列，先归零
    panel.set_devices(controller.store.all())
    check("托盘面板渲染卡片", len(panel._cards) == 5)
    panel._toggle_layout()
    check("面板可切单列", panel._layout_mode == "list")
    check("单列高度随行数变化", panel.height() == 340)   # 5 个设备显示 4 行
    panel._toggle_layout()
    check("面板可切回双列", panel._layout_mode == "grid")
    check("双列高度随行数变化", panel.height() == 268)   # 3 行
    # 窗口高度必须刚好等于内容需要的高度，少一像素底部圆角就会被挤出窗口
    check(
        "窗口高度等于内容高度（底部圆角完整）",
        panel.height() == panel._surface.layout().minimumSize().height(),
    )
    panel._layout_mode = "grid"
    # 挂件 / 托盘面板必须避开 WS_EX_TOOLWINDOW 与 Qt.Popup：这两种窗口
    # 浮窗必须是分层透明窗才吃得到每像素透明（WCA 亚克力），
    # 底盘透明度由 panel_color 按通透度计算
    panel_type = window.tray_panel.windowFlags() & Qt.WindowType_Mask
    check("挂件是分层透明窗", window.board.testAttribute(Qt.WA_TranslucentBackground))
    check("托盘面板是 Qt.Popup（点外自动收起）", panel_type == Qt.Popup)
    window._save_settings = lambda: None
    fluent_chrome.adopt_window_material(window.board)
    window._set_window_material("acrylic")
    window._set_window_material_strength(60)
    check("材质同步到挂件", window.board._applied_material == "acrylic")
    check("通透度同步到挂件", window.board._applied_strength == 60)
    check(
        "材质模式下挂件面板底色为半透明",
        fluent_chrome.panel_color(theme().palette.bg_elev).alpha() == 102,
    )
    window._set_window_material("solid")
    check(
        "纯色模式下挂件面板底色不透明",
        fluent_chrome.panel_color(theme().palette.bg_elev).alpha() == 255,
    )

    board = window.board
    window._sync_board_devices()
    check("挂件只放有开关的设备", 0 < len(board._cards) < 5)
    sample_card = next(iter(board._cards.values()))
    check("紧凑卡片不再响应整卡点击", not hasattr(sample_card, "clicked"))
    check(
        "电源键仍保留手型指针",
        sample_card._power.cursor().shape() == Qt.PointingHandCursor,
    )
    check("挂件标题带数量", "桌面挂件 · " in board._title.text())
    board.toggle_collapse()
    check("挂件可收起", board._collapsed is True)
    check("收起后隐藏卡片行", board._cards_row.isVisible() is False)
    board.toggle_collapse()
    check("挂件可展开", board._collapsed is False)
    board._locked = False           # 真实配置里可能已锁定，先归零再验证切换
    board._apply_state()
    board.toggle_lock()
    check("挂件可锁定", board._locked is True)
    board.toggle_lock()
    check("挂件可解锁", board._locked is False)

    window._save_settings = lambda: None
    core = controller.store.get("dev-heater")
    board.refresh_device(core)
    check("挂件单卡跟随刷新", board._cards["dev-heater"]._meta.text().startswith("卫生间"))

    # ---- 14. 独立窗口（主窗口最小化不该带走面板 / 挂件）----
    check("托盘面板不挂在主窗口下", window.tray_panel.parent() is None)
    check("桌面挂件不挂在主窗口下", window.board.parent() is None)

    # ---- 15. 自选设备与排序 ----
    switch_ids = [d.dev_id for d in window._default_order(True)]
    window._settings["board_devices"] = [switch_ids[2], switch_ids[0]]
    picked = window._ordered_devices("board_devices", require_switch=True)
    check(
        "自选顺序生效",
        [d.dev_id for d in picked] == [switch_ids[2], switch_ids[0]],
    )

    window._settings["board_devices"] = ["已删除的设备"]
    check("记录失效时回退默认", len(window._ordered_devices("board_devices")) > 0)

    window._settings.pop("board_devices", None)
    check(
        "未自选时默认在线优先",
        window._ordered_devices("board_devices")[0].online is not False,
    )

    # ---- 16. 设备选择对话框 ----
    from app.dialogs.device_picker import DevicePickerDialog  # noqa: E402

    devices = controller.store.all()
    dlg = DevicePickerDialog(
        "测试选择", devices, [devices[0].dev_id], max_count=3
    )
    check("选择器载入已选", dlg._selected.count() == 1)
    check("选择器载入可选", dlg._available.count() == len(devices) - 1)

    dlg._available.setCurrentRow(0)
    dlg._add_current()
    check("可加入设备", dlg._selected.count() == 2)
    dlg._selected.setCurrentRow(1)
    dlg._move(-1)
    check(
        "上移改变顺序",
        dlg.selected_ids() == [devices[1].dev_id, devices[0].dev_id],
    )
    dlg._move(1)
    check(
        "下移改变顺序",
        dlg.selected_ids() == [devices[0].dev_id, devices[1].dev_id],
    )
    dlg._selected.setCurrentRow(0)
    dlg._remove_current()
    check("可移出设备", dlg.selected_ids() == [devices[1].dev_id])
    dlg._reset_default()
    check("恢复默认清空已选", dlg._selected.count() == 0)

    limited = DevicePickerDialog(
        "上限测试", devices, [d.dev_id for d in devices[:2]], max_count=2
    )
    check("达到上限后禁用加入", limited._add_btn.isEnabled() is False)
    dlg.close()
    limited.close()
    dlg.deleteLater()
    limited.deleteLater()

    # ---- 17. 保存后对话框正常销毁（回归：点保存时 python 崩溃）----
    from PySide6.QtCore import QCoreApplication, QEvent, QTimer  # noqa: E402
    from PySide6.QtWidgets import QApplication as _QApp  # noqa: E402

    def _auto_accept() -> None:
        for widget in _QApp.topLevelWidgets():
            if isinstance(widget, DevicePickerDialog) and widget.isVisible():
                widget.accept()

    window._settings.pop("board_devices", None)
    before = {
        id(widget)
        for widget in _QApp.topLevelWidgets()
        if isinstance(widget, DevicePickerDialog)
    }
    QTimer.singleShot(60, _auto_accept)
    window._edit_board_devices()
    # deleteLater 走的是 DeferredDelete 事件，processEvents 不会处理，必须显式派发
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    check(
        "保存后不残留对话框",
        not [
            widget
            for widget in _QApp.topLevelWidgets()
            if isinstance(widget, DevicePickerDialog) and id(widget) not in before
        ],
    )
    check("保存结果已写进设置", bool(window._settings.get("board_devices")))

    # ---- 18. 重建控件不产生顶层窗口（回归：登录后"一堆窗口闪现"）----
    # setParent(None) 会把子控件提升成顶层窗口，Windows 会为它们建任务栏按钮。
    window._sync_tray_devices()
    window._sync_board_devices()
    window.dashboard.rebuild_cards()
    window.dashboard.reload_homes()
    stray = [
        type(widget).__name__
        for widget in _QApp.topLevelWidgets()
        if "Card" in type(widget).__name__ or "Chip" in type(widget).__name__
    ]
    check("重建不产生顶层卡片窗口", not stray)

    # ---- 19. 二次验证渠道（回归：没选渠道就说"验证码已发送至设备"）----
    from huawei_smartlife.auth import _default_channel  # noqa: E402
    from huawei_smartlife.models import (  # noqa: E402
        CHALLENGE_KIND_DEVICE,
        CHALLENGE_KIND_SMS,
        ChallengeChannel,
        LoginChallenge,
        channel_prompt,
    )

    device_ch = ChallengeChannel(
        name="nova 6 (5G)", account_type="-1", kind=CHALLENGE_KIND_DEVICE, sent=True
    )
    sms_ch = ChallengeChannel(
        name="138****0000", account_type="2", kind=CHALLENGE_KIND_SMS, sent=False
    )
    channels = (device_ch, sms_ch)

    # 默认走设备渠道：华为在登录请求被拒时已经把码推到设备上了，
    # 用户抬头就能看到，不用点任何按钮
    check("默认用已发送的设备渠道", _default_channel(channels) is device_ch)
    check("仅有短信渠道时退回去", _default_channel((sms_ch,)) is sms_ch)
    check("文案不暴露内部 accountType", "类型" not in channel_prompt(device_ch))
    check("设备渠道说明是华为推送", "华为" in channel_prompt(device_ch))
    check("未发送的短信渠道说「将发送」", "将发送" in channel_prompt(sms_ch))

    page = window.login_page
    sent_codes: list = []
    page.channel_requested.connect(sent_codes.append)
    page.show_challenge(
        LoginChallenge(
            prompt=channel_prompt(device_ch),
            challenge_name=device_ch.name,
            challenge_type=device_ch.account_type,
            channels=channels,
            kind=CHALLENGE_KIND_DEVICE,
        )
    )
    check("默认停在设备渠道", page._current_channel().kind == CHALLENGE_KIND_DEVICE)
    check("渠道下拉已收起", not page._channel_combo.isVisible())
    check("提示写明华为已推送", "华为" in page._challenge_prompt.text())
    check("按钮是「重新获取」", page._send_button.text() == "重新获取")
    check("设备渠道下按钮可用", page._send_button.isEnabled())

    # 点「重新获取」要重新发起登录（华为会推新码），而不是本地切渠道。
    # 先断开主窗口的连接，否则这里会真的发一次登录请求。
    try:
        page.login_requested.disconnect()
    except RuntimeError:
        pass
    relogin: list = []
    page.login_requested.connect(lambda account, _pwd, _remember: relogin.append(account))
    page._account.setText("138****0000")
    page._password.setText("secret")
    page._on_send_code()
    check("重新获取会重新发起登录", relogin == ["138****0000"])

    page._account.clear()
    page._password.clear()
    page._on_send_code()
    check("缺账号密码时给出提示", "账号" in page._error.text())
    page._account.setText("138****0000")
    page._password.setText("secret")

    # 短信渠道下按钮语义回到「发送」
    page.show_challenge(
        LoginChallenge(
            prompt=channel_prompt(sms_ch),
            challenge_name=sms_ch.name,
            challenge_type=sms_ch.account_type,
            channels=channels,
            kind=CHALLENGE_KIND_SMS,
        )
    )
    check(
        "短信渠道按钮是发送",
        page._send_button.text() in ("发送验证码", "重新发送"),
    )

    page.show_error("上一条错误提示")
    page._channel_combo.setCurrentIndex(0)   # 切回设备
    page._on_channel_changed(0)
    check("切换渠道会清掉旧错误", not page._error.isVisible())
    page.reset()

    # ---- 20. 记住登录状态（回归：取消勾选后下次打开仍是登录态）----
    import tempfile  # noqa: E402

    import app.controller as _ctrl_mod  # noqa: E402

    tmp_session = os.path.join(tempfile.gettempdir(), "wbsmart_smoke_session.json")
    original_path = _ctrl_mod.SESSION_PATH
    # 换成临时路径：绝不能拿用户真实的 session.json 做实验
    _ctrl_mod.SESSION_PATH = tmp_session
    try:
        ctrl = window.controller
        original_save = ctrl.client.save_session
        ctrl.client.save_session = lambda path: open(  # noqa: SIM115
            path, "w", encoding="utf-8"
        ).write("{}")

        if os.path.exists(tmp_session):
            os.remove(tmp_session)
        ctrl._remember_session = True
        ctrl._persist_session_if_needed()
        check("勾选记住会写入会话文件", os.path.exists(tmp_session))

        ctrl._remember_session = False
        ctrl._persist_session_if_needed()
        check("取消记住会删掉旧会话文件", not os.path.exists(tmp_session))
        check("没有会话文件时不尝试免密恢复", ctrl.restore_session() is False)

        ctrl.login("", "", False)
        check("login 会把开关状态记下来", ctrl._remember_session is False)
        window.login_page.clear_error()

        ctrl.client.save_session = original_save
    finally:
        _ctrl_mod.SESSION_PATH = original_path
        if os.path.exists(tmp_session):
            os.remove(tmp_session)

    # ---- 21. 挑战失败的提示（回归：只显示 resultCode=70008804）----
    from huawei_smartlife.models import challenge_error_hint  # noqa: E402

    hint_sms = challenge_error_hint("70008804", channels, CHALLENGE_KIND_SMS)
    check("错误提示带华为返回码", "70008804" in hint_sms)
    check("短信渠道失败时提示切到设备渠道", "华为设备" in hint_sms)
    hint_device = challenge_error_hint("70008804", channels, CHALLENGE_KIND_DEVICE)
    check("设备渠道失败时不再让用户切换", "再提交一次" not in hint_device)
    check(
        "未知错误码也带出原始码",
        "12345678" in challenge_error_hint("12345678", channels, CHALLENGE_KIND_SMS),
    )

    # ---- 22. 切换接收方式必须同步到后端（回归：切到设备渠道仍报 70008804）----
    from huawei_smartlife import auth as _auth_mod  # noqa: E402

    auth_obj = _auth_mod.HuaweiAuth.__new__(_auth_mod.HuaweiAuth)  # 不初始化网络
    auth_obj._pending = _auth_mod._PendingLogin(
        account="138****0000",
        encrypted_password="x",
        challenge_name=sms_ch.name,
        challenge_type=sms_ch.account_type,
        channels=channels,
    )
    switched = auth_obj.switch_challenge_channel(device_ch)
    check("切换后挂起类型变成 -1（设备）", auth_obj._pending.challenge_type == "-1")
    check("切换后返回的 kind 是 device", switched.kind == CHALLENGE_KIND_DEVICE)
    check("切换不改变渠道列表", switched.channels == channels)

    # 界面下拉切换要真的发出信号，否则后端永远收不到
    page.show_challenge(
        LoginChallenge(
            prompt=channel_prompt(sms_ch),
            challenge_name=sms_ch.name,
            challenge_type=sms_ch.account_type,
            channels=channels,
            kind=CHALLENGE_KIND_SMS,
        )
    )
    notified: list = []
    page.channel_switched.connect(notified.append)
    page._channel_combo.setCurrentIndex(0)          # 切到设备项
    check("下拉切换会通知后端", bool(notified))
    check("通知里带的是设备渠道", notified[-1].kind == CHALLENGE_KIND_DEVICE)
    page.reset()

    # ---- 23. 遥测中文化（回归：日志里全是原始 JSON）----
    from app.telemetry_text import describe_query, describe_telemetry  # noqa: E402

    names = {"dev-heater": "热水器"}
    name_of = lambda dev_id: names.get(dev_id, "")  # noqa: E731

    telemetry = describe_telemetry(
        {
            "body": {
                "devId": "dev-heater",
                "services": [{"sid": "power", "data": {"current": 1717}}],
            }
        },
        name_of,
    )
    check("遥测摘要带设备名", "热水器" in telemetry)
    check("遥测摘要翻译属性名", "电流" in telemetry)
    check("遥测摘要带单位", "1717mA" in telemetry)
    check("遥测摘要不再是 JSON", "{" not in telemetry and "services" not in telemetry)

    # 服务名已经包含属性名时不再重复：「视频开关 开关 关」→「视频开关 关」
    video = describe_telemetry(
        {
            "body": {
                "devId": "dev-unknown",
                "services": [{"sid": "videoSwitch", "data": {"on": 0}}],
            }
        },
        name_of,
    )
    check("服务名与属性名不重复", "开关 开关" not in video)
    check("开关值翻译成开/关", video.endswith("关"))

    # 空字符串字段是"未设置"，不该占位置
    visit = describe_telemetry(
        {
            "body": {
                "devId": "dev-unknown",
                "services": [
                    {"sid": "visitPoint5", "data": {"move": 0, "enable": 0, "name": "", "id": ""}}
                ],
            }
        },
        name_of,
    )
    check("空字段被跳过", "—" not in visit)
    check("访客点翻译成中文", "访客点" in visit)

    # 查询响应：不再把 UUID 整条路径打到界面
    query = describe_query("/devices/6bcc4cab-33d6/services/gateway/ntwk/WlanBasic", 5)
    check("查询响应翻成中文路径", "网关" in query and "WiFi 信息" in query)
    check("查询响应带条数", "5 项" in query)
    check("查询响应不再出现设备 UUID", "6bcc4cab" not in query)

    unknown = describe_telemetry({"body": {"devId": "abcdefgh-1234", "services": []}}, name_of)
    check("未知设备退化成短 ID", "abcdefgh" in unknown)
    check("无法解析的报文不抛异常", "无法解析" in describe_telemetry({"bad": 1}, name_of))

    # ---- 24. 运行日志按级别折叠（遥测默认不显示）----
    board = window.dashboard
    board.clear_logs()
    board.set_log_verbose(False)
    board.append_log("已连接实时通道", "info")
    board.append_log("[遥测] 热水器 · 电源 电流 1717mA", "detail")
    visible = board._log_view.toPlainText()
    check("普通日志照常显示", "已连接实时通道" in visible)
    check("遥测默认折叠", "1717mA" not in visible)

    board.set_log_verbose(True)
    check("勾选后显示遥测", "1717mA" in board._log_view.toPlainText())

    board.set_log_verbose(False)
    check("取消勾选后遥测再次隐藏", "1717mA" not in board._log_view.toPlainText())
    check("切换筛选不影响普通日志", "已连接实时通道" in board._log_view.toPlainText())

    board.clear_logs()
    check("清空日志同时清缓存", not board._log_entries)
    check("清空后视图为空", not board._log_view.toPlainText())

    # ---- 25. 协议调试订阅（默认关闭，可切换）----
    ctrl = window.controller
    # 不假设初始值为 False：本机 ui_settings 里可能真的开着（用户排查时会开），
    # 断言必须与环境无关，否则换台机器自检就红。
    capture_initial = ctrl._capture_enabled
    check("协议调试状态可读", isinstance(capture_initial, bool))
    ctrl.set_capture_enabled(True, reconnect=False)
    check("可开启协议调试", ctrl._capture_enabled is True)
    ctrl.set_capture_enabled(False, reconnect=False)
    check("可关闭协议调试", ctrl._capture_enabled is False)
    ctrl.set_capture_enabled(capture_initial, reconnect=False)
    # 未连接实时通道时切换不应触发重连（否则会打网络请求）
    check("未连接时不触发重连", ctrl._mqtt_connected is False)

    # ---- 26. 字段名与枚举值的中文翻译 ----
    from app.device_spec import humanize_key, translate_value  # noqa: E402

    check("枚举值翻译成中文", translate_value("idle") == "待机")
    check("大写枚举值也能翻", translate_value("RUNNING") == "运行中")
    check("未知值原样返回（不改设备名）", translate_value("HUAWEI") == "HUAWEI")
    check("中文值不受影响", translate_value("客厅灯") == "客厅灯")
    check("空值显示破折号", translate_value("") == "—")
    check("带序号的字段名保留数字", humanize_key("visitPoint6") == "访客点6")
    check("驼峰字段名逐词翻译", humanize_key("targetTemp") == "目标温度")
    check("整词优先于拆分", humanize_key("powerElectricity") == "电量统计")
    check(
        "未收录字段退化成英文而不是丢字符",
        humanize_key("fooBar") == "Foo Bar",
    )

    # ---- 27. 设备详情默认只留可操作项 ----
    from app.dialogs.device_dialog import DeviceDialog  # noqa: E402

    socket = controller.store.get("dev-socket")
    dialog = DeviceDialog(socket, window)
    check("详情窗默认不显示高级信息", dialog.show_advanced() is False)
    check("命令下发面板默认隐藏", dialog._command_panel.isHidden())
    default_sids = {prop.sid for prop, _row in dialog._rows}
    # 插座的开关已经由头部的三态电源开关承担，服务块里不再重复
    check("默认隐藏只读服务（电量统计）", "powerElectricity" not in default_sids)
    check(
        "过滤后为空时给出提示，而不是一片白",
        dialog._empty_hint is not None and "高级信息" in dialog._empty_hint.text(),
    )

    dialog._advanced_box.setChecked(True)
    app.processEvents()
    check("勾选后状态同步", dialog.show_advanced() is True)
    check("勾选后命令面板出现", not dialog._command_panel.isHidden())
    advanced_sids = {prop.sid for prop, _row in dialog._rows}
    check("勾选后显示只读服务", "powerElectricity" in advanced_sids)

    dialog._advanced_box.setChecked(False)
    app.processEvents()
    check("取消勾选后重新收起", dialog._command_panel.isHidden())
    dialog.close()

    # 电量这类日常指标即使在只读服务里也要保留
    watch = controller.store.get("dev-watch")
    watch_dialog = DeviceDialog(watch, window)
    watch_keys = {prop.key for prop, _row in watch_dialog._rows}
    check("电量属于日常指标，默认保留", "battery" in watch_keys)
    watch_dialog.close()

    # ---- 28. 滑块不吃滚轮（详情窗滚动时容易把设备调了）----
    from PySide6.QtCore import QPoint, QPointF  # noqa: E402
    from PySide6.QtGui import QWheelEvent  # noqa: E402
    from PySide6.QtWidgets import (  # noqa: E402
        QLabel,
        QScrollArea,
        QSlider,
        QVBoxLayout,
        QWidget,
    )

    from app.widgets.no_wheel import NoWheelSlider, _NoWheelMixin  # noqa: E402

    def wheel_event(delta: int = -120) -> QWheelEvent:
        return QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, delta),
            Qt.NoButton,
            Qt.NoModifier,
            Qt.NoScrollPhase,
            False,
        )

    # 对照组：证明这个测试确实能测出「滚轮改值」
    plain = QSlider(Qt.Horizontal)
    plain.setRange(0, 100)
    plain.setValue(50)
    QApplication.sendEvent(plain, wheel_event())
    check("对照：普通滑块会被滚轮改值", plain.value() != 50)

    safe = NoWheelSlider(Qt.Horizontal)
    safe.setRange(0, 100)
    safe.setValue(50)
    QApplication.sendEvent(safe, wheel_event())
    check("详情窗滑块不受滚轮影响", safe.value() == 50)

    # 滚轮要转给外层滚动区，否则用户滚页面就完全没反应
    area = QScrollArea()
    area.setWidgetResizable(True)
    holder = QWidget()
    holder_layout = QVBoxLayout(holder)
    for index in range(30):
        holder_layout.addWidget(QLabel(f"占位 {index}"))
    inner = NoWheelSlider(Qt.Horizontal)
    inner.setRange(0, 100)
    inner.setValue(50)
    holder_layout.addWidget(inner)
    area.setWidget(holder)
    area.resize(220, 120)
    area.show()
    app.processEvents()
    bar = area.verticalScrollBar()
    bar.setValue(0)
    before_scroll = bar.value()
    QApplication.sendEvent(inner, wheel_event())
    app.processEvents()
    check("滚轮转给滚动区，页面真的滚动", bar.value() > before_scroll)
    check("转发后滑块值仍然不变", inner.value() == 50)
    area.close()

    # 详情窗里的滑块必须都是这个版本
    slider_dialog = DeviceDialog(controller.store.get("dev-ac"), window)
    check(
        "详情窗滑块已换成无滚轮版本",
        all(isinstance(item, _NoWheelMixin) for item in slider_dialog.findChildren(QSlider)),
    )
    slider_dialog.close()

    # ---- 29. 设置里的「设备详情显示高级信息」----
    from app.dialogs.settings_dialog import SettingsDialog  # noqa: E402

    # 别把测试用的开关写进用户真实的 ui_settings.json
    original_settings = dict(window._settings)
    original_save = window._save_settings
    window._save_settings = lambda: None
    try:
        settings_dialog = SettingsDialog(
            "138****0000", [("h1", "我的家")], "all", parent=window
        )
        check("设置里默认不勾选高级信息", settings_dialog._advanced_box.isChecked() is False)

        detail = DeviceDialog(controller.store.get("dev-heater"), window)
        window._device_dialog = detail
        detail.show()
        app.processEvents()
        check("详情窗初始不含高级信息", detail.show_advanced() is False)

        seen: list[bool] = []
        settings_dialog.device_advanced_changed.connect(seen.append)
        settings_dialog.device_advanced_changed.connect(window._set_device_advanced)

        settings_dialog._advanced_box.setChecked(True)
        app.processEvents()
        check("设置开关会通知外部", seen == [True])
        check("已打开的详情窗立即跟着变", detail.show_advanced() is True)
        check("开关状态回写到设置", window._settings.get("device_advanced") is True)

        # 详情窗自己的勾选框也要同步，不能出现"内容展开了但框还是空的"
        check("详情窗勾选框同步", detail._advanced_box.isChecked() is True)

        settings_dialog._advanced_box.setChecked(False)
        app.processEvents()
        check("取消后详情窗也收回去", detail.show_advanced() is False)

        detail.close()
        app.processEvents()
        # 关掉的详情窗不该再被设置影响
        settings_dialog._advanced_box.setChecked(True)
        app.processEvents()
        check("已关闭的详情窗不再接收同步", detail.show_advanced() is False)
        settings_dialog.close()
    finally:
        window._save_settings = original_save
        window._settings = original_settings
        window._device_dialog = None

    # ---- 30. 控件类型：哪些该是开关/只读/输入框，而不是滑块 ----
    # 真实热水器上报的那一批字段（对着截图逐条核过）
    probe = Device(
        home_id="h1",
        dev_id="dev-probe",
        name="热水器",
        online=True,
        services={
            "heater": ServiceState(
                sid="heater",
                data={
                    "childLockSwitch": 0,
                    "ctlCapability": 1,
                    "delay": 0,
                    "electric": 0,
                    "indicator": 1,
                    "kitAuth": 1,
                    "timer": 0,
                    "targetTemp": 45,
                    "currentTemp": 38,
                    "power": 1717,
                },
            )
        },
    )
    kinds = {
        prop.key: prop.kind
        for spec in device_spec.build_service_specs(probe)
        for prop in spec.properties
    }
    labels = {
        prop.key: prop.label
        for spec in device_spec.build_service_specs(probe)
        for prop in spec.properties
    }

    check("0/1 的童锁是开关", kinds.get("childLockSwitch") == "toggle")
    check("0/1 的指示灯是开关", kinds.get("indicator") == "toggle")
    check("能力标志位只读而不是开关", kinds.get("ctlCapability") == "readonly_number")
    check("鉴权标志位只读", kinds.get("kitAuth") == "readonly_number")
    check("电量只读", kinds.get("electric") == "readonly_number")
    check("功率上报不被当成开关", kinds.get("power") == "readonly_number")
    check("当前温度只读", kinds.get("currentTemp") == "readonly_number")
    check("定时用输入框而不是滑块", kinds.get("timer") == "text")
    check("延迟用输入框而不是滑块", kinds.get("delay") == "text")
    check("可调温度仍是滑块", kinds.get("targetTemp") == "slider")

    check("童锁翻译成中文", labels.get("childLockSwitch") == "童锁开关")
    check("能力字段翻译成中文", labels.get("ctlCapability") == "控制能力")
    check("鉴权字段翻译成中文", labels.get("kitAuth") == "配网鉴权")
    check("currentTemp 不译成「电流温度」", labels.get("currentTemp") == "当前温度")

    # 输入框提交要还原成数字类型，否则设备收到的是字符串
    timer_prop = device_spec.PropertySpec(
        sid="heater", key="timer", label="定时", kind="text", value=0
    )
    check(
        "输入框按整数下发",
        DeviceDialog._coerce_text_value(timer_prop, " 30 ") == 30,
    )
    check(
        "非数字输入原样下发，不抛异常",
        DeviceDialog._coerce_text_value(timer_prop, "abc") == "abc",
    )

    # 数值要带单位，否则「45」看不出是摄氏度还是档位
    temp_prop = device_spec.PropertySpec(
        sid="heater",
        key="targetTemp",
        label="目标温度",
        kind="slider",
        value=45,
        minimum=30,
        maximum=75,
        step=1,
        is_int=True,
    )
    check(
        "滑块数值带单位",
        DeviceDialog._format_slider_value(temp_prop, 45) == "45°C",
    )
    no_unit_prop = device_spec.PropertySpec(
        sid="heater",
        key="ctlCapability",
        label="控制能力",
        kind="slider",
        value=1,
        minimum=0,
        maximum=5,
        step=1,
        is_int=True,
    )
    check(
        "没有单位的字段不瞎加",
        DeviceDialog._format_slider_value(no_unit_prop, 1) == "1",
    )

    # 定时类输入框要给出单位提示，否则「0」不知道是分钟还是秒
    check("定时有分钟单位", DeviceDialog._duration_unit("timer") == "分钟")
    check("延迟有分钟单位", DeviceDialog._duration_unit("delay") == "分钟")
    check("非时长字段不乱标单位", DeviceDialog._duration_unit("brightness") == "")

    # ---- 31. 「一功能一服务」结构：data 里只有一个 on ----
    # 这类设备把每个功能拆成独立服务，语义全在 sid 上。之前只按 key 判断，
    # 结果控制能力、定时、电量全被渲染成开关（用户截图里一整屏开关）。
    split = Device(
        home_id="h1",
        dev_id="dev-split",
        name="热水器",
        online=True,
        services={
            "childLockSwitch": ServiceState(sid="childLockSwitch", data={"on": 0}),
            "ctlCapability": ServiceState(sid="ctlCapability", data={"on": 1}),
            "delay": ServiceState(sid="delay", data={"on": 0}),
            "electric": ServiceState(sid="electric", data={"on": 0}),
            "indicator": ServiceState(sid="indicator", data={"on": 1}),
            "kitAuth": ServiceState(sid="kitAuth", data={"on": 1}),
            "timer": ServiceState(sid="timer", data={"on": 0}),
            "powerSwitch": ServiceState(sid="powerSwitch", data={"on": 1}),
        },
    )
    split_kinds = {
        spec.sid: prop.kind
        for spec in device_spec.build_service_specs(split)
        for prop in spec.properties
    }
    check("童锁仍是开关", split_kinds.get("childLockSwitch") == "toggle")
    check("指示灯仍是开关", split_kinds.get("indicator") == "toggle")
    check("控制能力不是开关", split_kinds.get("ctlCapability") == "readonly_number")
    check("配网鉴权不是开关", split_kinds.get("kitAuth") == "readonly_number")
    check("电量不是开关", split_kinds.get("electric") == "readonly_number")
    check("延迟是输入框", split_kinds.get("delay") == "text")
    check("定时是输入框", split_kinds.get("timer") == "text")

    # 童锁不能被当成主电源（否则头部显示"电源"其实是童锁）
    found_switch = device_spec.find_switch_service(split)
    check("主开关是真正的电源", found_switch is not None and found_switch[0] == "powerSwitch")

    # 有 on 键但没有电源类服务时，不应该硬抓一个当主开关
    no_power = Device(
        home_id="h1",
        dev_id="dev-nopower",
        name="热水器",
        online=True,
        services={
            "childLockSwitch": ServiceState(sid="childLockSwitch", data={"on": 0}),
            "timer": ServiceState(sid="timer", data={"on": 0}),
            "electric": ServiceState(sid="electric", data={"on": 0}),
        },
    )
    check(
        "没有电源服务时不乱认主开关",
        device_spec.find_switch_service(no_power) is None,
    )

    # ---- 32. 「运行日志显示原始协议报文」开关 ----
    raw_initial = controller._raw_protocol
    check("原始协议状态可读", isinstance(raw_initial, bool))

    raw_payload = {
        "header": {"notifyType": "deviceDataChanged", "from": "data-manager"},
        "body": {
            "devId": "dev-heater",
            "services": [{"sid": "delay", "data": {"num": 1, "enable": 0}}],
        },
    }
    board.clear_logs()
    board.set_log_verbose(True)

    controller.set_raw_protocol(True)
    check("开启后状态同步", controller._raw_protocol is True)
    controller._on_mqtt_message("/smartHome/signaltrans/v2/categories/command", raw_payload)
    # 日志经 dispatch 投递到主线程，得让事件循环跑一轮
    QTest.qWait(150)
    raw_text = board._log_view.toPlainText()
    check("原始模式输出完整 JSON", '"notifyType"' in raw_text and '"services"' in raw_text)
    check("原始模式保留缩进", "\n" in raw_text)
    check("原始模式不再翻译成中文摘要", "空调" not in raw_text)

    board.clear_logs()
    controller.set_raw_protocol(False)
    controller._on_mqtt_message("/smartHome/signaltrans/v2/categories/command", raw_payload)
    QTest.qWait(150)
    clean_text = board._log_view.toPlainText()
    check("关闭后恢复中文摘要", "延迟" in clean_text or "数值" in clean_text)
    check("关闭后不再输出 JSON", '"notifyType"' not in clean_text)
    controller.set_raw_protocol(raw_initial)

    # ---- 33. 定时任务服务是数组，不能给输入框 ----
    timer_dev = Device(
        home_id="h1",
        dev_id="dev-timer",
        name="空调",
        online=True,
        services={
            "timer": ServiceState(sid="timer", data={"timer": [], "num": 0}),
            "delay": ServiceState(sid="delay", data={"num": 30}),
        },
    )
    timer_specs = {spec.sid: spec for spec in device_spec.build_service_specs(timer_dev)}
    check("数组型定时服务只读（给了输入框也设不了）", timer_specs["timer"].readonly is True)
    check("纯数值的延迟仍可编辑", timer_specs["delay"].readonly is False)

    # ---- 34. 原始协议里的密码必须打码 ----
    from app.controller import _pretty_json  # noqa: E402

    raw_json = _pretty_json(
        {
            "body": {
                "WifiConfig": [{"WifiSsid": "X", "WpaPreSharedKey": "12345678"}],
            },
            "token": "abc",
        }
    )
    check("WiFi 密码被打码", "12345678" not in raw_json)
    check("打码位置占位可见", "***" in raw_json)
    check("token 被打码", '"token": "***"' in raw_json)
    check("非敏感字段保持原样", "WifiSsid" in raw_json)

    # ---- 35. 访客点保留序号 ----
    visit_text = describe_telemetry(
        {
            "body": {
                "devId": "x",
                "services": [
                    {"sid": "visitPoint5", "data": {"move": 0}},
                    {"sid": "visitPoint6", "data": {"move": 0}},
                ],
            }
        },
        lambda _d: "摄像头",
    )
    check("访客点保留序号可区分", "访客点5" in visit_text and "访客点6" in visit_text)

    # ---- 36. 定时任务数组翻译成可读时间窗 ----
    timer_tasks = [
        {
            "week": 0, "para": "on", "enable": 1, "start": "160046Z",
            "paraValue": -1, "end": "160546Z", "id": 1, "sid": "switch",
        },
        {
            "week": 0, "para": "on", "enable": 0, "start": "073000Z",
            "paraValue": 0, "end": "080000Z", "id": 2, "sid": "switch",
        },
    ]
    readable = device_spec.describe_timer_tasks(timer_tasks)
    check("定时任务解析出时间", "16:00:46" in readable and "16:05:46" in readable)
    check("定时任务解析出动作", "切换" in readable)
    check("多条任务逐条列出", "#1" in readable and "#2" in readable)
    check("停用的任务有标记", "已停用" in readable)
    check("空数组给出明确文案", device_spec.describe_timer_tasks([]) == "无定时任务")

    # 定时服务虽然只读，但「定时任务」这一行必须留在默认视图里
    ac_device = Device(
        home_id="h1",
        dev_id="dev-ac-timer",
        name="空调",
        online=True,
        services={
            "switch": ServiceState(sid="switch", data={"on": 0}),
            "timer": ServiceState(sid="timer", data={"num": 1, "timer": timer_tasks}),
        },
    )
    timer_dialog = DeviceDialog(ac_device, window)
    timer_labels = {prop.label for prop, _row in timer_dialog._rows}
    check("默认视图能看到定时任务", "定时任务" in timer_labels)
    check("定时任务不给编辑控件", "switch" not in {prop.sid for prop, _row in timer_dialog._rows})
    timer_dialog.close()

    # ---- 37. 命令面板「填入当前值」：原样照抄设备上报的 data ----
    fill_dialog = DeviceDialog(ac_device, window, show_advanced=True)
    for index in range(fill_dialog._svc_combo.count()):
        label = fill_dialog._svc_combo.itemText(index)
        if fill_dialog._svc_labels.get(label) == "timer":
            fill_dialog._svc_combo.setCurrentIndex(index)
            break
    fill_dialog._fill_current_data()
    filled = fill_dialog._data_edit.text()
    check("填入当前值带出定时数组", '"timer"' in filled and '"num"' in filled)
    try:
        filled_ok = isinstance(json.loads(filled), dict)
    except ValueError:
        filled_ok = False
    check("填入的内容是合法 JSON 对象", filled_ok)
    check("填入后光标在开头（能看见字段名）", fill_dialog._data_edit.cursorPosition() == 0)
    fill_dialog.close()

    # ---- 38. 主动查询：URI 解析 + 查询结果回填设备状态 ----
    from app.controller import _split_service_uri
    from app.state import DeviceStore

    check(
        "服务 URI 能拆出设备与服务",
        _split_service_uri("/devices/dev-1/services/timer") == ("dev-1", "timer"),
    )
    check("非服务 URI 解析为空", _split_service_uri("/users/u1") == ("", ""))
    check("空 URI 不会抛异常", _split_service_uri(None) == ("", ""))

    query_store = DeviceStore()
    query_store.replace_snapshot(
        DiscoverySnapshot(
            homes=[Home(home_id="h1", name="家")],
            devices=[
                Device(
                    home_id="h1",
                    dev_id="dev-q",
                    name="空调",
                    online=True,
                    services={"timer": ServiceState(sid="timer", data={"num": 0, "timer": []})},
                )
            ],
        )
    )
    new_tasks = [
        {
            "id": 3,
            "enable": 1,
            "week": 0,
            "start": "170000Z",
            "end": "170500Z",
            "para": "on",
            "paraValue": 1,
            "sid": "switch",
        }
    ]
    changed = query_store.apply_service_data(
        "dev-q", "timer", {"num": 1, "timer": new_tasks}
    )
    check("查询结果能回填到设备", changed is True)
    check(
        "回填后定时任务变成设备实际内容",
        query_store.get("dev-q").services["timer"].data["timer"] == new_tasks,
    )
    check(
        "同样的查询结果再回填不报变化",
        query_store.apply_service_data("dev-q", "timer", {"num": 1, "timer": new_tasks})
        is False,
    )
    check(
        "包成 services 数组的回包也能认",
        query_store.apply_service_data(
            "dev-q", "timer", {"services": [{"sid": "timer", "data": {"num": 2}}]}
        )
        is True,
    )
    check(
        "未知设备不会炸",
        query_store.apply_service_data("dev-none", "timer", {"num": 1}) is False,
    )

    # ---- 39. 错误回包不能当成服务数据 ----
    from app.controller import _is_error_body, _summarize_service_data

    check("errcode=408 的回包识别为错误", _is_error_body({"errcode": 408}) is True)
    check("errcode=0 的回包不算错误", _is_error_body({"errcode": 0}) is False)
    check("没有 errcode 的服务数据不算错误", _is_error_body({"num": 1}) is False)
    check(
        "定时数据摘要带出时间与动作",
        "17:00:00" in _summarize_service_data("timer", {"num": 1, "timer": new_tasks})
        and "开关" in _summarize_service_data("timer", {"num": 1, "timer": new_tasks}),
    )

    # ---- 40. 摄像头：型号判定 + RTSP 地址 ----
    from huawei_smartlife.camera import (
        RtspCamera,
        looks_like_camera,
        nvr_support,
        parse_rtsp_url,
        rtsp_banner,
    )

    def cam_device(dev_name, model=None):
        return Device(home_id="h1", dev_id="cam1", name=dev_name, model=model, online=True)

    check(
        "室外 3K 判定为开放 RTSP",
        nvr_support(cam_device("门口摄像头", "小豚当家室外摄像头3K版")).ok is True,
    )
    check(
        "室外 5 4K 判定为开放 RTSP",
        nvr_support(cam_device("院子", "鸿蒙智选 小豚当家室外摄像头5 4K版")).ok is True,
    )
    check(
        "AI 全彩双频版判不支持",
        nvr_support(cam_device("客厅", "AI全彩摄像头 双频版")).ok is False,
    )
    # 关键回归：型号里同时含「室外」和「4G」，否定判断必须优先
    check(
        "室外 4G 版仍判不支持",
        nvr_support(cam_device("院子", "室外摄像头4G版")).ok is False,
    )
    check(
        "T5 双摄版判不支持",
        nvr_support(cam_device("门口", "室外摄像头T5 3K双摄版")).ok is False,
    )
    check("鲸瞳判不支持", nvr_support(cam_device("楼道", "鲸瞳Max")).ok is False)
    check("型号缺失时不乱下结论", nvr_support(cam_device("摄像头")).ok is None)
    check("小豚在家被识别为摄像头", looks_like_camera(cam_device("小豚当家")))

    rtsp = RtspCamera("门口", "192.0.2.10", "admin", "DemoPw2Test", stream="sub")
    check(
        "子码流走 /onvif2",
        rtsp.rtsp_url == "rtsp://admin:DemoPw2Test@192.0.2.10:554/onvif2",
    )
    rtsp.stream = "main"
    check("主码流走 /onvif1", rtsp.rtsp_url.endswith("/onvif1"))
    check(
        "对外展示的地址不含明文密码",
        "DemoPw2Test" not in rtsp.masked_url and "***" in rtsp.masked_url,
    )
    parsed = parse_rtsp_url("rtsp://admin:p%40ss@192.0.2.10/onvif1")
    check(
        "贴进来的地址能解析（密码解码）",
        parsed.username == "admin" and parsed.password == "p@ss",
    )
    check("路径决定主/子码流", parsed.stream == "main" and parsed.resolved_path == "onvif1")
    check("密码含特殊字符时重新编码", "p%40ss" in parsed.rtsp_url)
    check("不可达地址不抛异常", rtsp_banner("192.0.2.1", timeout=0.2) is None)

    from app.dialogs.camera_dialog import CameraDialog

    open_dialog = CameraDialog(
        cam_device("门口摄像头", "小豚当家室外摄像头3K版"),
        {"host": "192.0.2.10", "username": "admin", "password": "x", "stream": "main"},
    )
    open_cfg = open_dialog.config()
    check(
        "摄像头窗口回填上次配置",
        open_cfg["host"] == "192.0.2.10" and open_cfg["stream"] == "main",
    )
    check("支持的型号给出开流指引", "硬盘录像机" in open_dialog._tip.text())

    blocked_dialog = CameraDialog(cam_device("客厅摄像头", "AI全彩摄像头 双频版"))
    check("不支持的型号直接说明原因", "私有加密" in blocked_dialog._tip.text())
    check(
        "空 IP 时不发起连接",
        blocked_dialog._current_camera() is None and "IP" in blocked_dialog._status.text(),
    )
    open_dialog.close()
    blocked_dialog.close()

    print()
    print(f"SMOKE TEST PASSED ({len(PASSED)} 项)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
