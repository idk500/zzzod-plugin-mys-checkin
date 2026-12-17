from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import ClassVar

from one_dragon.base.operation.application import application_const
from one_dragon.base.operation.operation_edge import node_from
from one_dragon.base.operation.operation_node import operation_node
from one_dragon.base.operation.operation_round_result import OperationRoundResult
from one_dragon.utils import os_utils
from one_dragon.utils.log_utils import log
from zzz_od.application.zzz_application import ZApplication
from zzz_od.context.zzz_context import ZContext

from . import mys_checkin_const, mys_login_backend
from .mys_checkin_config import MysCheckinConfig
from .zzz_compat import factory_record_kwargs


def _can_spawn_python() -> bool:
    """判断 sys.executable 是否为可直接运行 .py 脚本的 Python 解释器。

    Runtime 打包版（如 OneDragon-RuntimeLauncher.exe）下 sys.executable 指向启动器本身，
    直接传脚本路径会触发启动器 argparse 报错（退出码 2）。
    """
    if getattr(sys, 'frozen', False):
        return False
    name = os.path.basename(sys.executable or '').lower()
    return name in ('python', 'python.exe', 'pythonw', 'pythonw.exe') or name.startswith('python3')


def build_result_message(result: dict | None, proc_output: list[str] | None = None,
                         headline: str = '签到结果：') -> str:
    """把结构化结果渲染成逐模块明细；没有结构化结果时回退子进程输出尾部。

    三态必须分开说：完成 / 未启用跳过（非成功）/ 失败（含第一条原因）。
    """
    lines = [headline]
    modules = (result or {}).get('modules') or []
    if modules:
        for m in modules:
            name = m.get('name') or '?'
            status = m.get('status')
            errors = m.get('errors') or []
            if status == 'disabled':
                lines.append(f'⚪ {name}：未启用，跳过（非成功）')
            elif status == 'ok':
                lines.append(f'✅ {name}：完成')
            else:
                first = errors[0] if errors else '原因未知，详见日志'
                more = f'（共 {len(errors)} 项）' if len(errors) > 1 else ''
                lines.append(f'❌ {name}：失败——{first}{more}')
        if (result or {}).get('need_relogin'):
            lines.append('登录态已失效，需重新登录（设置页「米游社签到」可登录）')
    else:
        tail = ' | '.join((proc_output or [])[-3:]) or '无输出'
        lines.append(f'未取得结构化结果，子进程输出尾部：{tail}')
    return '\n'.join(lines)


class MysCheckinApp(ZApplication):
    """米游社签到：一条龙运行时顺便签到，不操作游戏。

    内核为 vendored DailyCheckIn/checkin.py（MIT, 单文件, 仅依赖 requests）：
    - run  = 执行今日签到（游戏签到 + 米游币打卡，state.json 当日防重签）
    - test = 只查询登录/签到状态（对应本应用 probe 模式）
    - 凭据在 vendor/config.json（用户首次登录生成，永不入库）

    本应用全程不发游戏请求、不截图不识别，只托管子进程并汇总结果。
    """

    STATUS_DONE: ClassVar[str] = '签到完成'
    STATUS_SKIP: ClassVar[str] = '今日已完成'

    def __init__(self, ctx: ZContext):
        ZApplication.__init__(
            self,
            ctx=ctx,
            app_id=mys_checkin_const.APP_ID,
            op_name=mys_checkin_const.APP_NAME,
            node_max_retry_times=3,
            **factory_record_kwargs(),
        )
        self.config: MysCheckinConfig = self.ctx.run_context.get_config(
            app_id=mys_checkin_const.APP_ID,
            instance_idx=self.ctx.current_instance_idx,
            group_id=application_const.DEFAULT_GROUP_ID,
        )

        self.vendor_dir: str = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 'vendor')
        self.checkin_py: str = os.path.join(self.vendor_dir, 'checkin.py')
        self.config_json: str = os.path.join(self.vendor_dir, 'config.json')
        self.state_json: str = os.path.join(self.vendor_dir, 'state.json')
        self.last_result_json: str = os.path.join(self.vendor_dir, 'last_result.json')
        self.dialog_py: str = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), 'mys_login_dialog.py')

        self.skip_today: bool = False
        self.proc_output: list[str] = []
        self.proc_returncode: int | None = None
        self.last_result: dict | None = None
        self.fail_message: str | None = None

    # ---------- 辅助 ----------

    def _load_json(self, path: str) -> dict:
        try:
            with open(path, encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}

    def _today_all_done(self) -> bool:
        """state.json 显示今日全部启用模块已完成（checkin.py 自己也会跳，这里省一次进程）"""
        state = self._load_json(self.state_json)
        if state.get('date') != f'{datetime.now():%Y-%m-%d}':
            return False
        cfg = self._load_json(self.config_json)
        mi = cfg.get('mihoyo', {})
        if mi.get('enabled', True):
            if state.get('mihoyo_game') is not True:
                return False
            if mi.get('bbs_checkin', True) and state.get('mihoyo_bbs') is not True:
                return False
        return True

    def _run_checkin(self, command: str) -> OperationRoundResult:
        """执行 checkin.py，输出实时落日志。

        普通 Python 环境走子进程隔离；打包版运行时（sys.executable 非 python）走工作线程内置调用。
        """
        if not _can_spawn_python():
            return self._run_checkin_in_process(command)
        cmd = [sys.executable, self.checkin_py, command]
        log.info('[米游社签到] 执行: %s (超时 %ds)', ' '.join(cmd[1:]),
                 self.config.timeout_seconds)
        self.proc_output = []
        self.last_result = None  # 防止误读上一轮的 last_result.json
        # 子进程默认按系统代码页(GBK)输出中文，主进程按 UTF-8 解码会变成乱码。
        # 强制子进程用 UTF-8，签到明细才能在一条龙日志里正常阅读。
        child_env = dict(os.environ)
        child_env['PYTHONIOENCODING'] = 'utf-8'
        child_env['PYTHONUTF8'] = '1'
        try:
            proc = subprocess.run(
                cmd, cwd=self.vendor_dir,
                capture_output=True, text=True, encoding='utf-8',
                errors='replace', timeout=self.config.timeout_seconds,
                env=child_env,
            )
            self.proc_returncode = proc.returncode
            for line in (proc.stdout or '').splitlines():
                self.proc_output.append(line)
                log.info('[checkin] %s', line)
            for line in (proc.stderr or '').splitlines():
                self.proc_output.append(line)
                log.warning('[checkin] %s', line)
        except subprocess.TimeoutExpired:
            return self.round_fail(f'子进程超时({self.config.timeout_seconds}s)，'
                                   f'可在配置调大 timeout_seconds')
        except Exception as e:
            return self.round_fail(f'子进程启动失败: {e}')

        if self.proc_returncode != 0:
            tail = ' | '.join(self.proc_output[-3:])
            return self.round_fail(f'checkin.py 退出码 {self.proc_returncode}: {tail}')
        return self.round_success()

    def _run_checkin_in_process(self, command: str) -> OperationRoundResult:
        """打包版运行时下，在工作线程中直接加载并执行 vendored checkin.py 内核。"""
        log.info('[米游社签到] 执行(内置): %s %s (超时 %ds)',
                 self.checkin_py, command, self.config.timeout_seconds)
        captured: list[str] = []
        self.proc_output = captured
        self.last_result = None  # 防止误读上一轮的 last_result.json
        self.proc_returncode = None

        output_lock = threading.Lock()

        class _CaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                try:
                    msg = self.format(record)
                except Exception:
                    msg = record.getMessage()
                with output_lock:
                    captured.append(msg)
                if record.levelno >= logging.WARNING:
                    log.warning('[checkin] %s', msg)
                else:
                    log.info('[checkin] %s', msg)

        result_box: dict[str, object] = {}

        def _worker() -> None:
            ck_logger = None
            added_handlers: list[logging.Handler] = []
            old_propagate = True
            old_level = logging.NOTSET
            try:
                ck = mys_login_backend.load_core()
                ck_logger = ck.log
                old_propagate = ck_logger.propagate
                old_level = ck_logger.level
                ck_logger.propagate = False
                ck_logger.setLevel(logging.INFO)

                capture_handler = _CaptureHandler()
                capture_handler.setFormatter(logging.Formatter('%(message)s'))
                ck_logger.addHandler(capture_handler)
                added_handlers.append(capture_handler)

                try:
                    ck.LOG_DIR.mkdir(exist_ok=True)
                    file_handler = logging.FileHandler(
                        ck.LOG_DIR / f'checkin_{datetime.now():%Y-%m-%d}.log',
                        encoding='utf-8',
                    )
                    file_handler.setFormatter(logging.Formatter(
                        '%(asctime)s [%(levelname)s] %(message)s',
                        datefmt='%Y-%m-%d %H:%M:%S',
                    ))
                    ck_logger.addHandler(file_handler)
                    added_handlers.append(file_handler)
                except Exception:
                    pass

                rc = ck.cmd_test() if command == 'test' else ck.cmd_run()
                result_box['rc'] = int(rc)
            except Exception as e:
                result_box['error'] = e
            finally:
                if ck_logger is not None:
                    for h in added_handlers:
                        try:
                            ck_logger.removeHandler(h)
                            h.close()
                        except Exception:
                            pass
                    ck_logger.propagate = old_propagate
                    ck_logger.setLevel(old_level)

        worker = threading.Thread(
            target=_worker, name='mys_checkin_worker', daemon=True)
        worker.start()
        worker.join(timeout=self.config.timeout_seconds)

        if worker.is_alive():
            return self.round_fail(
                f'签到执行超时({self.config.timeout_seconds}s)，'
                f'可在配置调大 timeout_seconds')

        if 'error' in result_box:
            return self.round_fail(f'签到内核执行异常: {result_box["error"]}')

        self.proc_returncode = int(result_box.get('rc', 1))
        if self.proc_returncode != 0:
            tail = ' | '.join(self.proc_output[-3:])
            return self.round_fail(
                f'checkin.py 退出码 {self.proc_returncode}: {tail}')
        return self.round_success()

    # ---------- 登录协助弹窗 ----------

    def _file_mtime(self, path: str) -> float | None:
        try:
            return os.path.getmtime(path)
        except OSError:
            return None

    def _has_stoken(self) -> bool:
        return bool((self._load_json(self.config_json).get('mihoyo') or {})
                    .get('stoken'))

    def _run_login_dialog(self) -> bool:
        """弹出独立登录窗口并等待（限时），返回是否检测到登录已更新。

        双保险不阻塞：窗口自身倒计时自动关闭 + 宿主侧 wait(超时+60s) 后强杀。
        无论结果如何本方法都会返回，链路继续走。
        """
        wait = self.config.popup_wait_seconds
        mtime_before = self._file_mtime(self.config_json)
        if not _can_spawn_python():
            log.warning('[米游社签到] 当前为打包版运行时，跳过独立登录弹窗（请到插件设置页重新登录）')
            return False
        cmd = [sys.executable, self.dialog_py, '--auto-close', str(wait)]
        log.info('[米游社签到] 弹出登录助手 (最多等待 %ds，超时自动关闭不影响一条龙)', wait)
        child_env = dict(os.environ)
        child_env['PYTHONIOENCODING'] = 'utf-8'
        child_env['PYTHONUTF8'] = '1'
        try:
            proc = subprocess.Popen(
                cmd, cwd=os.path.dirname(self.dialog_py), env=child_env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            log.warning('[米游社签到] 弹出登录助手失败（不阻塞，继续）: %s', e)
            return False
        try:
            rc: int | None = proc.wait(timeout=wait + 60)
        except subprocess.TimeoutExpired:
            log.warning('[米游社签到] 登录助手超时未退出，强制结束（不阻塞，继续）')
            try:
                proc.terminate()
            except Exception:
                pass
            rc = None
        if rc == 0:
            return True
        # 兜底：窗口被直接点 X（退出码 2）但用户其实已完成登录
        return (self._file_mtime(self.config_json) != mtime_before
                and self._has_stoken())

    def _write_result(self, status: str) -> None:
        out_dir = os.path.join(
            os_utils.get_path_under_work_dir('.debug'), 'mys_checkin')
        os.makedirs(out_dir, exist_ok=True)
        report = {
            'finished_at': time.strftime('%Y-%m-%d %H:%M:%S'),
            'status': status,
            'probe_mode': self.config.probe_mode,
            'returncode': self.proc_returncode,
            'modules': (self.last_result or {}).get('modules') or [],
            'state': self._load_json(self.state_json),
        }
        try:
            with open(os.path.join(out_dir, 'last_run.json'), 'w',
                      encoding='utf-8') as f:
                json.dump(report, f, ensure_ascii=False, indent=1)
        except Exception as e:
            log.warning(f'写结果失败: {e}')

    # ---------- 节点 ----------

    @operation_node(name='凭据预检', is_start_node=True)
    def precheck(self) -> OperationRoundResult:
        if not os.path.exists(self.checkin_py):
            return self.round_fail('vendor/checkin.py 缺失，插件安装不完整')
        cfg = self._load_json(self.config_json)
        mi = cfg.get('mihoyo', {})
        if not (mi.get('stoken') or mi.get('cookie_token')):
            return self.round_fail(
                '尚未登录米游社：在本机运行 vendor/checkin.py 的 login 子命令'
                '(或上游 GUI)登录一次，生成的 config.json 会落在 vendor 目录')
        if self._today_all_done():
            self.skip_today = True
            log.info('[米游社签到] state.json 显示今日已完成，跳过')
            return self.round_success(self.STATUS_SKIP)
        return self.round_success()

    @node_from(from_name='凭据预检')
    @operation_node(name='执行签到')
    def do_checkin(self) -> OperationRoundResult:
        if self.skip_today:
            return self.round_success(self.STATUS_SKIP)
        return self._run_checkin('test' if self.config.probe_mode else 'run')

    @node_from(from_name='执行签到', success=False)
    @operation_node(name='失败协助')
    def assist_on_fail(self) -> OperationRoundResult:
        """失败时给出三态明细；登录态失效且开关打开则弹窗协助，超时不阻塞。"""
        if self.skip_today:
            # 兜底：跳过路径（round_success）按边定义本不应进入本节点，
            # 防御边配置被改动后拿 None 的 proc_returncode 误报"子进程超时"
            return self.round_success(self.STATUS_SKIP)
        if self.proc_returncode == 0:
            return self.round_success()
        if self.proc_returncode is None:
            # 子进程超时/启动失败：内核没跑完，last_result.json 不可信
            self.fail_message = build_result_message(
                None, self.proc_output, '签到子进程超时或启动失败：')
            return self.round_fail(self.fail_message)
        self.last_result = self._load_json(self.last_result_json)
        self.fail_message = build_result_message(
            self.last_result, self.proc_output, '签到失败：')
        log.warning('[米游社签到] %s', self.fail_message.replace('\n', '；'))
        if not self.config.popup_on_fail:
            return self.round_fail(self.fail_message)
        if not self.last_result.get('need_relogin'):
            log.info('[米游社签到] 非登录态问题，不弹窗')
            return self.round_fail(self.fail_message)
        if self._run_login_dialog():
            command = 'test' if self.config.probe_mode else 'run'
            log.info('[米游社签到] 检测到登录已更新，自动执行 %s 一次', command)
            self._run_checkin(command)
            if self.proc_returncode == 0:
                self.last_result = self._load_json(self.last_result_json)
                verb = '重新登录后探测通过' if self.config.probe_mode else '重新登录后重签成功'
                return self.round_success(verb)
            self.last_result = self.last_result or self._load_json(self.last_result_json)
            self.fail_message = build_result_message(
                self.last_result, self.proc_output, '重新登录后仍失败：')
            return self.round_fail(self.fail_message)
        return self.round_fail(self.fail_message
                               + '；登录助手超时或未完成登录，已跳过且不阻塞后续应用')

    @node_from(from_name='执行签到')
    @node_from(from_name='失败协助', success=False)
    @node_from(from_name='失败协助')
    @operation_node(name='汇总结果')
    def summarize(self) -> OperationRoundResult:
        if self.skip_today:
            self._write_result(self.STATUS_SKIP)
            return self.round_success(self.STATUS_SKIP)
        if self.proc_returncode != 0:
            self._write_result('FAIL')
            msg = self.fail_message or build_result_message(
                self.last_result, self.proc_output, '签到失败：')
            return self.round_fail(msg)
        self.last_result = self.last_result or self._load_json(self.last_result_json)
        detail = build_result_message(self.last_result, self.proc_output,
                                      '逐模块结果：')
        for line in detail.splitlines():
            log.info('[米游社签到] %s', line)
        self._write_result(self.STATUS_DONE)
        log.info('[米游社签到] 完成 (probe=%s)', self.config.probe_mode)
        return self.round_success(self.STATUS_DONE)
