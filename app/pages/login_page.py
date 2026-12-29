"""登录页：账号密码 + 二次验证（Fluent 风格卡片）。

交互流程
--------
1. 输入华为账号（手机号 / 邮箱）与密码 → 登录；
2. 若账号开了二次验证，页面就地展开「验证码」区块，可选渠道并发送；
3. 提交验证码 → 登录成功 → 主窗口切到设备看板。

所有网络动作都交给控制器，本页只负责收集输入与展示状态。
"""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

import fluentqt
from fluentqt.textfields import Label, LineEdit

from huawei_smartlife.models import (
    CHALLENGE_KIND_DEVICE,
    CHALLENGE_KIND_EMAIL,
    CHALLENGE_KIND_SMS,
    ChallengeChannel,
    LoginChallenge,
    channel_prompt,
)

from ..theme import theme


class LoginPage(QWidget):
    """登录视图（Fluent）。"""

    login_requested = Signal(str, str, bool)   # account, password, remember
    code_submitted = Signal(str)               # code
    channel_requested = Signal(object)         # ChallengeChannel，要求发送验证码
    channel_switched = Signal(object)          # ChallengeChannel，只切换校验方式

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._challenge: LoginChallenge | None = None
        self._channels: list[ChallengeChannel] = []
        self._build()

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------
    def _build(self) -> None:
        self.setObjectName("LoginSurface")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(40, 24, 40, 40)
        outer.setAlignment(Qt.AlignCenter)

        card = fluentqt.Card(self)
        card.setFixedWidth(440)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(36, 32, 36, 28)
        layout.setSpacing(10)

        title = Label("登录华为账号", card, fluentTypography=fluentqt.FontRole.BodyLargeStrong)
        title.setStyleSheet("font-size: 24px; font-weight: 600;")
        layout.addWidget(title)

        subtitle = Label("登录后可查看与控制「智慧生活」中的设备", card)
        subtitle.setStyleSheet(f"color: {theme().palette.text_2};")
        layout.addWidget(subtitle)
        layout.addSpacing(10)

        # ---- 账号 ----
        layout.addWidget(self._field_label("账号", card))
        self._account = LineEdit(card)
        self._account.setPlaceholderText("手机号 或 邮箱")
        self._account.setClearButtonEnabled(True)
        self._account.setMinimumHeight(34)
        layout.addWidget(self._account)

        # ---- 密码 ----
        layout.addWidget(self._field_label("密码", card))
        password_row = QHBoxLayout()
        password_row.setSpacing(8)
        self._password = LineEdit(card)
        self._password.setPlaceholderText("华为账号密码")
        self._password.setEchoMode(LineEdit.EchoMode.Password)
        self._password.setMinimumHeight(34)
        password_row.addWidget(self._password, 1)
        self._show_password = self._button("显示", subtle=True)
        self._show_password.setFixedWidth(64)
        self._show_password.setCheckable(True)
        self._show_password.toggled.connect(self._toggle_password_echo)
        password_row.addWidget(self._show_password)
        layout.addLayout(password_row)

        # ---- 记住登录 ----
        remember_row = QHBoxLayout()
        remember_row.setSpacing(10)
        self._remember_switch = fluentqt.ToggleSwitch(card, isOn=True)
        remember_row.addWidget(self._remember_switch, 0, Qt.AlignVCenter)
        remember_label = Label("记住登录状态（会话保存在本机）", card)
        remember_row.addWidget(remember_label, 1)
        layout.addLayout(remember_row)

        # ---- 错误提示 ----
        self._error = Label("", card)
        self._error.setWordWrap(True)
        self._error.setStyleSheet(f"color: {theme().palette.danger};")
        self._error.hide()
        layout.addWidget(self._error)

        self._login_button = self._button("登  录", accent=True)
        self._login_button.setMinimumHeight(38)
        self._login_button.clicked.connect(self._on_login)
        layout.addWidget(self._login_button)

        # ---- 二次验证（默认隐藏）----
        self._challenge_box = QWidget(card)
        challenge_layout = QVBoxLayout(self._challenge_box)
        challenge_layout.setContentsMargins(0, 6, 0, 0)
        challenge_layout.setSpacing(8)

        self._challenge_prompt = Label("", self._challenge_box)
        self._challenge_prompt.setWordWrap(True)
        challenge_layout.addWidget(self._challenge_prompt)

        channel_row = QHBoxLayout()
        channel_row.setSpacing(8)
        # 渠道不再让用户选：默认就是华为推到设备上的那条验证码。
        # 控件保留（内部仍靠索引驱动），但永远不显示。
        self._channel_combo = fluentqt.ComboBox(self._challenge_box)
        self._channel_combo.setMinimumWidth(150)
        self._channel_combo.currentIndexChanged.connect(self._on_channel_changed)
        self._channel_combo.hide()
        channel_row.addWidget(self._channel_combo, 0)
        channel_row.addStretch(1)
        self._send_button = self._button("改用短信", subtle=True)
        self._send_button.clicked.connect(self._on_send_code)
        channel_row.addWidget(self._send_button)
        challenge_layout.addLayout(channel_row)

        code_row = QHBoxLayout()
        code_row.setSpacing(8)
        self._code = LineEdit(self._challenge_box)
        self._code.setPlaceholderText("输入验证码")
        self._code.setMinimumHeight(34)
        self._code.returnPressed.connect(self._on_submit_code)
        code_row.addWidget(self._code, 1)
        self._submit_button = self._button("验证并登录", accent=True)
        self._submit_button.clicked.connect(self._on_submit_code)
        code_row.addWidget(self._submit_button)
        challenge_layout.addLayout(code_row)

        layout.addWidget(self._challenge_box)
        self._challenge_box.hide()

        layout.addSpacing(4)
        disclaimer = Label(
            "非官方客户端：基于社区对智慧生活云端协议的逆向研究，不会上传你的密码。\n"
            "仅限个人学习研究使用。",
            card,
        )
        disclaimer.setWordWrap(True)
        disclaimer.setStyleSheet(f"color: {theme().palette.text_3}; font-size: 12px;")
        layout.addWidget(disclaimer)

        outer.addWidget(card)
        self._account.setFocus()

    def _button(self, text: str, *, accent: bool = False, subtle: bool = False):
        button = fluentqt.Button(text, self)
        if accent:
            button.setFluentStyle(fluentqt.Button.ButtonStyle.Accent)
        elif subtle:
            button.setFluentStyle(fluentqt.Button.ButtonStyle.Subtle)
        button.setCursor(Qt.PointingHandCursor)
        return button

    def _field_label(self, text: str, parent: QWidget) -> Label:
        label = Label(text, parent, fluentTypography=fluentqt.FontRole.BodyStrong)
        return label

    # ------------------------------------------------------------------
    # 主题
    # ------------------------------------------------------------------
    def apply_theme(self) -> None:
        palette = theme().palette
        self._error.setStyleSheet(f"color: {palette.danger};")
        self._challenge_prompt.setStyleSheet(f"color: {palette.text};")
        self.update()

    # ------------------------------------------------------------------
    # 行为
    # ------------------------------------------------------------------
    def _remember(self) -> bool:
        getter = getattr(self._remember_switch, "isOn", None) or getattr(
            self._remember_switch, "isChecked", None
        )
        return bool(getter()) if callable(getter) else True

    def _toggle_password_echo(self, shown: bool) -> None:
        self._password.setEchoMode(LineEdit.EchoMode.Normal if shown else LineEdit.EchoMode.Password)
        self._show_password.setText("隐藏" if shown else "显示")

    def _on_login(self) -> None:
        account = self._account.text().strip()
        password = self._password.text()
        if not account:
            self.show_error("请输入华为账号（手机号或邮箱）。")
            self._account.setFocus()
            return
        if not password:
            self.show_error("请输入账号密码。")
            self._password.setFocus()
            return
        self.clear_error()
        self.login_requested.emit(account, password, self._remember())

    def _on_send_code(self) -> None:
        channel = self._current_channel()
        if channel is not None and channel.is_sms:
            self.channel_requested.emit(channel)
            return
        # 设备渠道：重新发起一次登录，让华为推一条新验证码
        account = self._account.text().strip()
        password = self._password.text()
        if not account or not password:
            self.show_error("请先填写账号和密码，再重新获取验证码。")
            return
        self.login_requested.emit(account, password, self._remember())

    def _on_submit_code(self) -> None:
        code = self._code.text().strip()
        if not code:
            self.show_error("请输入收到的验证码。")
            return
        self.clear_error()
        self.code_submitted.emit(code)

    # ------------------------------------------------------------------
    # 外部驱动
    # ------------------------------------------------------------------
    def set_busy(self, busy: bool, message: str = "") -> None:
        self._login_button.setEnabled(not busy)
        self._submit_button.setEnabled(not busy)
        self._send_button.setEnabled(not busy)
        if busy:
            self._login_button.setText(message or "处理中…")
        else:
            self._sync_channel_state()
            self._login_button.setText("登  录")

    def show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.show()

    def clear_error(self) -> None:
        self._error.clear()
        self._error.hide()

    def show_challenge(self, challenge: LoginChallenge) -> None:
        """展开验证码区块。"""
        self._challenge = challenge
        self._channels = list(challenge.channels)

        self._channel_combo.blockSignals(True)
        self._channel_combo.clear()
        for channel in self._channels:
            self._channel_combo.addItem(self._channel_label(channel))
        index = 0
        for position, channel in enumerate(self._channels):
            if channel.kind == challenge.kind:
                index = position
                break
        if self._channels:
            self._channel_combo.setCurrentIndex(index)
        self._channel_combo.blockSignals(False)

        self._sync_channel_state()
        self._challenge_box.show()
        self._code.setFocus()
        self.clear_error()

    # ---------- 验证渠道 ----------
    @staticmethod
    def _channel_label(channel: ChallengeChannel) -> str:
        prefix = {
            CHALLENGE_KIND_SMS: "短信",
            CHALLENGE_KIND_EMAIL: "邮件",
            CHALLENGE_KIND_DEVICE: "华为设备",
        }.get(channel.kind, "验证")
        return f"{prefix} · {channel.name}"

    def _current_channel(self) -> ChallengeChannel | None:
        index = self._channel_combo.currentIndex()
        if 0 <= index < len(self._channels):
            return self._channels[index]
        return None

    def _on_channel_changed(self, _index: int) -> None:
        self._sync_channel_state()
        self.clear_error()
        channel = self._current_channel()
        if channel is not None:
            self.channel_switched.emit(channel)

    def focus_code(self) -> None:
        """把焦点放回验证码输入框（提交失败后方便直接重输）。"""
        if self._challenge_box.isVisible():
            self._code.setFocus()
            self._code.selectAll()

    def challenge_visible(self) -> bool:
        return self._challenge_box.isVisible()

    def clear_challenge_input(self) -> None:
        """新发起一次登录时清空验证码：旧的码一定已经作废。"""
        self._code.clear()

    def _sync_channel_state(self) -> None:
        """下拉换项时同步提示文案与「发送」按钮的可用性。"""
        channel = self._current_channel()
        if channel is None:
            fallback = self._challenge.prompt if self._challenge else ""
            self._challenge_prompt.setText(fallback or "需要二次验证，请获取验证码。")
            self._send_button.setEnabled(False)
            return

        self._challenge_prompt.setText(channel_prompt(channel))
        if channel.kind == CHALLENGE_KIND_DEVICE:
            self._send_button.setVisible(True)
            self._send_button.setText("重新获取")
            self._send_button.setEnabled(True)
        elif channel.is_sms:
            self._send_button.setVisible(True)
            self._send_button.setText("重新发送" if channel.sent else "发送验证码")
            self._send_button.setEnabled(True)
        else:
            self._send_button.setVisible(False)

    def reset(self) -> None:
        """登出后清空敏感输入。"""
        self._password.clear()
        self._code.clear()
        self._challenge = None
        self._channels = []
        self._challenge_box.hide()
        self.clear_error()
        self._login_button.setText("登  录")
        self._login_button.setEnabled(True)

    def set_account_hint(self, account: str) -> None:
        if account and not self._account.text():
            self._account.setText(account)
