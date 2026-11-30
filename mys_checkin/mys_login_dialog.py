# -*- coding: utf-8 -*-
"""米游社登录助手（独立弹窗进程）。

由插件宿主在「签到失败且登录态失效」时弹出，让用户当场用手机号 + 短信验证码
重新登录；窗口自带倒计时自动关闭，宿主侧另持一道超时强杀——两道保险确保
绝不阻塞一条龙链路。窗口关闭/超时只影响本次协助，签到按原结果上报。

设计约束：
  - 独立进程自带 QApplication，不依赖宿主 GUI 是否在跑（无头计划任务也能弹，
    用户回桌面后仍可操作）；
  - 仅依赖 PySide6 + 同目录 mys_login_backend（内核 checkin.py），
    不 import 基座任何模块，保证在任何运行形态下都能启动；
  - 隐私：手机号只在本次进程内存里使用，不写盘、不打日志、回显只保留前 3 位。

用法::

    python mys_login_dialog.py [--auto-close 300]

退出码：0=登录成功；2=用户直接关窗；3=倒计时自动关闭。
"""
from __future__ import annotations

import argparse
import sys

from PySide6.QtCore import Qt, QThread, QTimer, Signal
from PySide6.QtWidgets import (QApplication, QGridLayout, QLabel, QLineEdit,
                               QPushButton, QVBoxLayout, QWidget)

import mys_login_backend


class SmsSendRunner(QThread):
    """后台发送验证码，网络请求不阻塞界面"""

    result_signal = Signal(bool, str)

    def __init__(self, mobile: str, parent=None) -> None:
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

    def __init__(self, mobile: str, code: str, parent=None) -> None:
        QThread.__init__(self, parent)
        self._mobile: str = mobile
        self._code: str = code

    def run(self) -> None:
        try:
            ok, msg = mys_login_backend.verify_sms(self._mobile, self._code)
        except Exception as e:
            ok, msg = False, f'登录失败：{e}'
        self.result_signal.emit(ok, msg)


class LoginDialog(QWidget):
    """登录窗口：倒计时自动关闭，登录成功 3 秒后自动退出"""

    def __init__(self, auto_close_seconds: int) -> None:
        QWidget.__init__(self)
        self._auto_close_seconds: int = max(30, int(auto_close_seconds))
        self._remaining: int = self._auto_close_seconds
        self._login_ok: bool = False
        self._pending_mobile: str = ''
        self._sms_runner: SmsSendRunner | None = None
        self._verify_runner: SmsVerifyRunner | None = None

        self.setWindowTitle('米游社登录助手')
        self.setWindowFlags(Qt.WindowType.Window
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setFixedSize(430, 240)

        layout = QVBoxLayout(self)

        tip = QLabel('签到失败：登录态已失效。输入手机号重新登录即可恢复，\n'
                     '不处理也不影响一条龙继续运行（倒计时后自动关闭）。')
        tip.setWordWrap(True)
        layout.addWidget(tip)

        grid = QGridLayout()
        grid.addWidget(QLabel('手机号：'), 0, 0)
        self.mobile_input = QLineEdit()
        self.mobile_input.setPlaceholderText('仅本次登录使用，不保存')
        self.mobile_input.setMaxLength(13)
        grid.addWidget(self.mobile_input, 0, 1)

        grid.addWidget(QLabel('验证码：'), 1, 0)
        self.code_input = QLineEdit()
        self.code_input.setPlaceholderText('6 位短信验证码')
        self.code_input.setMaxLength(6)
        grid.addWidget(self.code_input, 1, 1)

        self.send_btn = QPushButton('发送验证码')
        self.send_btn.clicked.connect(self._on_send_code)
        grid.addWidget(self.send_btn, 0, 2)
        self.login_btn = QPushButton('登录')
        self.login_btn.clicked.connect(self._on_verify)
        grid.addWidget(self.login_btn, 1, 2)
        layout.addLayout(grid)

        self.status_label = QLabel('状态：等待操作')
        layout.addWidget(self.status_label)

        self.countdown_label = QLabel('')
        layout.addWidget(self.countdown_label)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._on_tick)
        self._timer.start(1000)
        self._on_tick()  # 立即渲染一次

    # ---------- 倒计时 ----------

    def _on_tick(self) -> None:
        self._remaining -= 1
        if self._remaining <= 0:
            self._close_with(3, '倒计时结束，自动关闭')
            return
        self.countdown_label.setText(
            f'{self._remaining} 秒后自动关闭（关闭不影响一条龙继续运行）')

    def _close_with(self, exit_code: int, reason: str) -> None:
        self.status_label.setText(f'状态：{reason}')
        self._timer.stop()
        QApplication.exit(exit_code)

    # ---------- 登录 ----------

    def _on_send_code(self) -> None:
        mobile = self.mobile_input.text().strip()
        mobile = mobile.replace('+86', '').replace(' ', '').replace('-', '')
        if len(mobile) != 11 or not mobile.isdigit():
            self.status_label.setText('状态：手机号格式不对，需要 11 位数字')
            return
        self._pending_mobile = mobile
        self._set_running(True, f'正在向 {mys_login_backend.mask(mobile)} 发送验证码…')
        self._sms_runner = SmsSendRunner(mobile, self)
        self._sms_runner.result_signal.connect(self._on_sms_sent)
        self._sms_runner.start()

    def _on_sms_sent(self, ok: bool, msg: str) -> None:
        self._set_running(False, msg)
        if ok:
            self.code_input.setFocus()

    def _on_verify(self) -> None:
        code = self.code_input.text().strip()
        if len(self._pending_mobile) != 11:
            self.status_label.setText('状态：请先发送验证码')
            return
        if len(code) != 6 or not code.isdigit():
            self.status_label.setText('状态：请输入 6 位短信验证码')
            return
        self._set_running(True, '正在登录…')
        self._verify_runner = SmsVerifyRunner(self._pending_mobile, code, self)
        self._verify_runner.result_signal.connect(self._on_verify_done)
        self._verify_runner.start()

    def _on_verify_done(self, ok: bool, msg: str) -> None:
        self._set_running(False, msg)
        if ok:
            self._login_ok = True
            self.status_label.setText('状态：登录成功！稍后自动关闭，一条龙将自动重签。')
            self._remaining = 3  # 3 秒后走自动关闭，退出码也用 0

    def _set_running(self, running: bool, text: str) -> None:
        self.send_btn.setEnabled(not running)
        self.login_btn.setEnabled(not running)
        if text:
            self.status_label.setText(f'状态：{text}')

    def closeEvent(self, event) -> None:  # noqa: N802
        if not self._login_ok:
            self._timer.stop()
            QApplication.exit(2)


def main() -> int:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace') \
        if hasattr(sys.stdout, 'reconfigure') else None
    parser = argparse.ArgumentParser(description='米游社登录助手')
    parser.add_argument('--auto-close', type=int, default=300,
                        help='倒计时秒数，到点自动关闭（默认 300）')
    args = parser.parse_args()

    app = QApplication.instance() or QApplication(sys.argv)
    win = LoginDialog(args.auto_close)
    win.show()
    rc = app.exec()
    # 退出码语义：0=登录成功（倒计时被改成 3 秒后正常退出也算），
    # 2=用户关窗，3=倒计时超时。宿主以「config.json 是否更新」做最终兜底判定。
    if win._login_ok:
        return 0
    return rc if rc in (2, 3) else 3


if __name__ == '__main__':
    sys.exit(main())
