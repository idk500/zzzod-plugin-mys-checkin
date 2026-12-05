from __future__ import annotations

import time

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget
from qfluentwidgets import FluentIcon, InfoBar, LineEdit, PushButton

from one_dragon.base.operation.application import application_const
from one_dragon.utils.i18_utils import gt
from one_dragon_qt.widgets.column import Column
from one_dragon_qt.widgets.setting_card.check_box_setting_card import (
    CheckBoxSettingCard,
)
from one_dragon_qt.widgets.setting_card.multi_push_setting_card import (
    MultiPushSettingCard,
)
from one_dragon_qt.widgets.setting_card.switch_setting_card import (
    SwitchSettingCard,
)
from one_dragon_qt.widgets.vertical_scroll_interface import (
    VerticalScrollInterface,
)

from . import mys_login_backend

if TYPE_CHECKING:
    from zzz_od.context.zzz_context import ZContext


class SmsSendRunner(QThread):
    """后台发送验证码，网络请求不阻塞界面"""

    result_signal = Signal(bool, str)

    def __init__(self, mobile: str, parent: QWidget | None = None) -> None:
        QThread.__init__(self, parent)
        self._mobile: str = mobile

    def run(self) -> None:
        try:
            ok, msg = mys_login_backend.send_sms(self._mobile)
        except Exception as e:
            ok, msg = False, f'发送失败：{e}'
        self.result_signal.emit(ok, msg)


class SmsVerifyRunner(QThread):
    """后台完成登录（网络请求 + 凭据落盘）"""

    result_signal = Signal(bool, str)

    def __init__(self, mobile: str, code: str, parent: QWidget | None = None) -> None:
        QThread.__init__(self, parent)
        self._mobile: str = mobile
        self._code: str = code

    def run(self) -> None:
        try:
            ok, msg = mys_login_backend.verify_sms(self._mobile, self._code)
        except Exception as e:
            ok, msg = False, f'登录失败：{e}'
        self.result_signal.emit(ok, msg)


class QrCreateRunner(QThread):
    """后台创建扫码登录二维码（网络请求不阻塞界面）"""

    result_signal = Signal(object, str, str)  # png 字节（None=失败）, 展示文本, ticket

    def __init__(self, parent: QWidget | None = None) -> None:
        QThread.__init__(self, parent)

    def run(self) -> None:
        try:
            png, text, ticket = mys_login_backend.qr_create()
        except Exception as e:
            png, text, ticket = None, f"创建二维码失败：{e}", ""
        self.result_signal.emit(png, text, ticket)


class QrPollRunner(QThread):
    """后台轮询扫码状态；确认后凭据由内核落盘"""

    status_signal = Signal(str)      # "Scanned" / "Expired"
    done_signal = Signal(bool, str)  # 是否成功, 消息

    def __init__(self, ticket: str, parent: QWidget | None = None) -> None:
        QThread.__init__(self, parent)
        self._ticket: str = ticket
        self._stop: bool = False

    def stop(self) -> None:
        self._stop = True

    def run(self) -> None:
        deadline = time.time() + 300
        while not self._stop and time.time() < deadline:
            try:
                qr = mys_login_backend.qr_query(self._ticket)
            except Exception as e:
                self.done_signal.emit(False, f"轮询扫码状态失败：{e}")
                return
            status = qr.get("status", "")
            if status == "Confirmed":
                ok, msg = mys_login_backend.qr_finish(
                    qr.get("payload") or {}, qr.get("cookies") or {})
                self.done_signal.emit(ok, msg)
                return
            if status == "Scanned":
                self.status_signal.emit("Scanned")
            elif status == "Expired":
                self.status_signal.emit("Expired")
                return
            time.sleep(2.5)
        if not self._stop:
            self.done_signal.emit(False, "等待扫码超时（5 分钟），请重新生成二维码")


class MysCheckinSettingInterface(VerticalScrollInterface):
    """米游社签到配置页：登录入口 + 签到选项。

    登录用手机号 + 短信验证码，与 CLI 入口 mys_login.py 同一内核；
    手机号不进配置、不落日志，登录成功后凭据由内核存入 vendor/config.json。
    """

    def __init__(self, ctx: ZContext, parent=None):
        self.ctx: ZContext = ctx

        VerticalScrollInterface.__init__(
            self,
            object_name='mys_checkin_setting_interface',
            content_widget=None, parent=parent,
            nav_text_cn='米游社签到'
        )

        self._status: dict = {}
        self._pending_mobile: str = ''
        self._sms_runner: SmsSendRunner | None = None
        self._verify_runner: SmsVerifyRunner | None = None
        self._updating_checkboxes: bool = False
        self._qr_runner: QrCreateRunner | None = None
        self._qr_poll: QrPollRunner | None = None
        self._qr_ticket: str = ''

    def get_content_widget(self) -> QWidget:
        content = Column()

        # ── 账号登录 ──
        self.login_card = MultiPushSettingCard(
            icon=FluentIcon.PEOPLE,
            title='米游社账号',
            content='未登录',
            btn_list=[],
        )
        content.add_widget(self.login_card)

        self.mobile_input = LineEdit()
        self.mobile_input.setPlaceholderText(gt('手机号（仅本次登录使用，不保存）'))
        self.mobile_input.setMaxLength(13)
        self.mobile_input.setFixedWidth(220)

        self.code_input = LineEdit()
        self.code_input.setPlaceholderText(gt('短信验证码'))
        self.code_input.setMaxLength(6)
        self.code_input.setFixedWidth(120)

        self.send_code_btn = PushButton(text=gt('发送验证码'))
        self.send_code_btn.clicked.connect(self._on_send_code)
        self.login_btn = PushButton(text=gt('登录'))
        self.login_btn.clicked.connect(self._on_verify)
        self.logout_btn = PushButton(text=gt('退出登录'))
        self.logout_btn.clicked.connect(self._on_logout)

        self.login_input_card = MultiPushSettingCard(
            icon=FluentIcon.SEND,
            title='手机号验证码登录',
            content='发送验证码后输入 6 位短信码完成登录',
            btn_list=[self.mobile_input, self.code_input, self.send_code_btn,
                      self.login_btn, self.logout_btn],
        )
        content.add_widget(self.login_input_card)

        # ── 扫码登录（推荐）──
        # 2026-12 起 stoken 兑换 cookie_token 的接口已被米游社停用，
        # 游戏签到凭据只能通过扫码（web 通道）或登录响应直接下发获取。
        self.qr_image_label = QLabel()
        self.qr_image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_image_label.setFixedSize(200, 200)
        self.qr_generate_btn = PushButton(text=gt('生成二维码'))
        self.qr_generate_btn.clicked.connect(self._on_qr_generate)
        # 二维码组件缺失时的兜底：可选中可复制的链接输入框（默认隐藏）
        self.qr_url_input = LineEdit()
        self.qr_url_input.setReadOnly(True)
        self.qr_url_input.setPlaceholderText('二维码组件不可用时的登录链接')
        self.qr_url_input.setVisible(False)
        self.qr_url_input.setMinimumWidth(220)
        self.qr_copy_btn = PushButton(text=gt('复制链接'))
        self.qr_copy_btn.setVisible(False)
        self.qr_copy_btn.clicked.connect(self._on_qr_copy)
        self.qr_card = MultiPushSettingCard(
            icon=FluentIcon.QRCODE,
            title='扫码登录（推荐）',
            content='生成二维码后用米游社 App 扫一扫，游戏签到凭据直接下发',
            btn_list=[self.qr_image_label, self.qr_generate_btn,
                      self.qr_url_input, self.qr_copy_btn],
        )
        # SettingCardBase 默认 setFixedHeight(50) 会把 200x200 的二维码
        # 裁剪成一条横条导致无法扫，这里单独加高卡片容纳完整二维码
        self.qr_card.setFixedHeight(240)
        content.add_widget(self.qr_card)

        # ── 失败协助 ──
        self.popup_switch = SwitchSettingCard(
            icon=FluentIcon.INFO,
            title='失败时弹出登录助手',
            content='登录态失效导致签到失败时弹出窗口让用户当场重登；'
                    '窗口倒计时自动关闭，不阻塞一条龙',
        )
        self.popup_switch.value_changed.connect(self._on_popup_changed)
        content.add_widget(self.popup_switch)

        self.popup_wait_input = LineEdit()
        self.popup_wait_input.setPlaceholderText('300')
        self.popup_wait_input.setFixedWidth(100)
        self.popup_wait_save_btn = PushButton(text=gt('保存秒数'))
        self.popup_wait_save_btn.clicked.connect(self._on_popup_wait_save)
        self.popup_wait_card = MultiPushSettingCard(
            icon=FluentIcon.STOP_WATCH,
            title='登录助手等待秒数',
            content='弹窗倒计时自动关闭的秒数（最小 30，默认 300）',
            btn_list=[self.popup_wait_input, self.popup_wait_save_btn],
        )
        content.add_widget(self.popup_wait_card)

        # ── 签到选项 ──
        self.bbs_switch = SwitchSettingCard(
            icon=FluentIcon.SHARE,
            title='米游币打卡',
            content='登录具备完整权限时可一并完成米游币打卡',
        )
        self.bbs_switch.value_changed.connect(self._on_bbs_changed)
        content.add_widget(self.bbs_switch)

        self.game_cards: dict[str, CheckBoxSettingCard] = {}
        for game_key, game_name in mys_login_backend.MI_GAMES.items():
            card = CheckBoxSettingCard(
                icon=FluentIcon.GAME,
                title=game_name,
                content='',
            )
            card.check_box.stateChanged.connect(self._on_game_sign_changed)
            self.game_cards[game_key] = card
            content.add_widget(card)

        return content

    def on_interface_shown(self) -> None:
        VerticalScrollInterface.on_interface_shown(self)
        self._refresh_status()
        self._refresh_assist_cards()

    def on_interface_hidden(self) -> None:
        VerticalScrollInterface.on_interface_hidden(self)
        self._pending_mobile = ''
        if self._qr_poll is not None:
            self._qr_poll.stop()
            self._qr_poll = None

    # ---------- 状态刷新 ----------

    def _refresh_status(self) -> None:
        self._status = mys_login_backend.get_status()
        if not self._status.get('ok'):
            self.login_card.setContent(f'内核加载失败：{self._status.get("message")}')
            self.logout_btn.setVisible(False)
            return

        if self._status.get('logged_in'):
            uid = self._status.get('uid') or ''
            has_ct = self._status.get('has_cookie_token')
            ct_text = 'cookie_token 正常' if has_ct else 'cookie_token 待续期（会自动重试）'
            self.login_card.setContent(f'已登录 uid={uid}，{ct_text}')
        else:
            self.login_card.setContent('未登录，请在下方用手机号验证码登录')

        self.logout_btn.setVisible(bool(self._status.get('logged_in')))

        self._updating_checkboxes = True
        self.bbs_switch.setValue(bool(self._status.get('bbs_checkin')),
                                 emit_signal=False)
        signed_games = set(self._status.get('game_sign') or [])
        for game_key, card in self.game_cards.items():
            card.check_box.blockSignals(True)
            card.check_box.setChecked(game_key in signed_games)
            card.check_box.blockSignals(False)
        self._updating_checkboxes = False

    # ---------- 扫码登录 ----------

    def _on_qr_generate(self) -> None:
        self.qr_generate_btn.setEnabled(False)
        self.qr_card.setContent('正在生成二维码…')
        self.qr_image_label.clear()
        self._qr_runner = QrCreateRunner(self)
        self._qr_runner.result_signal.connect(self._on_qr_created)
        self._qr_runner.start()

    def _on_qr_created(self, png, text: str, ticket: str) -> None:
        self.qr_generate_btn.setEnabled(True)
        if png:
            pix = QPixmap()
            pix.loadFromData(png)
            self.qr_image_label.setPixmap(
                pix.scaled(self.qr_image_label.size(),
                           Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation))
            self.qr_url_input.setVisible(False)
            self.qr_copy_btn.setVisible(False)
            self._qr_ticket = ticket
            self.qr_card.setContent('请用米游社 App → 我 → 左上角扫一扫')
            self._qr_poll = QrPollRunner(ticket, self)
            self._qr_poll.status_signal.connect(self._on_qr_status)
            self._qr_poll.done_signal.connect(self._on_qr_done)
            self._qr_poll.start()
        elif text.startswith('http'):
            # 二维码渲染失败的兜底：可选中可复制的链接（不再塞进 content
            # 标签——那里不可选中且会被截断）
            self.qr_image_label.clear()
            self.qr_url_input.setText(text)
            self.qr_url_input.setVisible(True)
            self.qr_copy_btn.setVisible(True)
            self.qr_card.setContent('二维码组件不可用：点击「复制链接」发到手机'
                                    '浏览器打开，确认登录即可')
            self._show_toast('请复制链接到手机浏览器完成登录', error=False)
        else:
            self.qr_image_label.clear()
            self.qr_url_input.setVisible(False)
            self.qr_copy_btn.setVisible(False)
            self.qr_card.setContent(f'生成失败：{text}')
            self._show_toast(f'生成二维码失败：{text}', error=True)

    def _on_qr_copy(self) -> None:
        """复制兜底链接到剪贴板。"""
        url = self.qr_url_input.text()
        if url:
            QApplication.clipboard().setText(url)
            self._show_toast('链接已复制，可发送到手机浏览器打开', error=False)

    def _on_qr_status(self, status: str) -> None:
        if status == 'Scanned':
            self.qr_card.setContent('已扫码，请在手机上确认登录…')
        elif status == 'Expired':
            self.qr_card.setContent('二维码已过期，请重新生成')
            self._show_toast('二维码已过期，请点击「生成二维码」重新生成', error=True)

    def _on_qr_done(self, ok: bool, msg: str) -> None:
        self._show_toast(msg, error=not ok)
        if ok:
            self.qr_card.setContent('登录成功，凭据已保存')
            self._refresh_status()

    # ---------- 登录 ----------

    def _on_send_code(self) -> None:
        mobile = self.mobile_input.text().strip().replace('+86', '')
        mobile = mobile.replace(' ', '').replace('-', '')
        if len(mobile) != 11 or not mobile.isdigit():
            self._show_toast('手机号格式不对，需要 11 位数字', error=True)
            return
        self._pending_mobile = mobile

        self._set_login_running(True, '正在发送验证码…')
        self._sms_runner = SmsSendRunner(mobile, self)
        self._sms_runner.result_signal.connect(self._on_sms_sent)
        self._sms_runner.start()

    def _on_sms_sent(self, ok: bool, msg: str) -> None:
        self._set_login_running(False, msg)
        self._show_toast(msg, error=not ok)
        if ok:
            self.code_input.setFocus()

    def _on_verify(self) -> None:
        code = self.code_input.text().strip()
        if len(self._pending_mobile) != 11:
            self._show_toast('请先发送验证码', error=True)
            return
        if len(code) != 6 or not code.isdigit():
            self._show_toast('请输入 6 位短信验证码', error=True)
            return

        self._set_login_running(True, '正在登录…')
        self._verify_runner = SmsVerifyRunner(self._pending_mobile, code, self)
        self._verify_runner.result_signal.connect(self._on_verify_done)
        self._verify_runner.start()

    def _on_verify_done(self, ok: bool, msg: str) -> None:
        self._set_login_running(False, msg)
        self._show_toast(msg, error=not ok)
        if ok:
            self._pending_mobile = ''
            self.mobile_input.clear()
            self.code_input.clear()
            self._refresh_status()

    def _on_logout(self) -> None:
        ok, msg = mys_login_backend.logout()
        self._show_toast(msg, error=not ok)
        if ok:
            self._refresh_status()

    def _set_login_running(self, running: bool, text: str = '') -> None:
        self.send_code_btn.setEnabled(not running)
        self.login_btn.setEnabled(not running)
        if text:
            self.login_input_card.setContent(text)

    # ---------- 配置 ----------

    def _load_config(self):
        from . import mys_checkin_const
        return self.ctx.run_context.get_config(
            app_id=mys_checkin_const.APP_ID,
            instance_idx=self.ctx.current_instance_idx,
            group_id=application_const.DEFAULT_GROUP_ID,
        )

    def _on_popup_changed(self, value: bool) -> None:
        try:
            self._load_config().popup_on_fail = value
        except Exception as e:
            self._show_toast(f'保存失败：{e}', error=True)
            self._refresh_assist_cards()

    def _on_popup_wait_save(self) -> None:
        text = self.popup_wait_input.text().strip()
        if not text.isdigit() or int(text) < 30:
            self._show_toast('请输入不小于 30 的整数秒数', error=True)
            return
        try:
            self._load_config().popup_wait_seconds = int(text)
            self._show_toast('已保存')
            self.popup_wait_input.clear()
        except Exception as e:
            self._show_toast(f'保存失败：{e}', error=True)

    def _refresh_assist_cards(self) -> None:
        try:
            cfg = self._load_config()
            self.popup_switch.setValue(bool(cfg.popup_on_fail), emit_signal=False)
            self.popup_wait_card.setContent(
                f'当前：{cfg.popup_wait_seconds} 秒后自动关闭')
        except Exception:
            pass

    def _on_bbs_changed(self, value: bool) -> None:
        ok, msg = mys_login_backend.set_bbs_checkin(value)
        if not ok:
            self._show_toast(f'保存失败：{msg}', error=True)
            self._refresh_status()

    def _on_game_sign_changed(self) -> None:
        if self._updating_checkboxes:
            return
        selected = [key for key, card in self.game_cards.items()
                    if card.check_box.isChecked()]
        if len(selected) == 0:
            self._show_toast('至少保留一个签到游戏', error=True)
            self._refresh_status()
            return
        ok, msg = mys_login_backend.set_game_sign(selected)
        if not ok:
            self._show_toast(f'保存失败：{msg}', error=True)
        self._refresh_status()

    def _show_toast(self, message: str, error: bool = False) -> None:
        if error:
            InfoBar.error(
                title='', content=message,
                orient=Qt.Orientation.Horizontal, isClosable=True,
                duration=5000, parent=self,
            )
        else:
            InfoBar.success(
                title='', content=message,
                orient=Qt.Orientation.Horizontal, isClosable=True,
                duration=3000, parent=self,
            )
