from one_dragon.base.operation.application.application_config import ApplicationConfig
from . import mys_checkin_const


class MysCheckinConfig(ApplicationConfig):

    def __init__(self, instance_idx: int, group_id: str):
        ApplicationConfig.__init__(
            self,
            app_id=mys_checkin_const.APP_ID,
            instance_idx=instance_idx,
            group_id=group_id,
        )

    @property
    def probe_mode(self) -> bool:
        """探测模式: 只运行 checkin.py test 查询登录/签到状态, 不执行真实签到

        默认关闭 —— 开着等于只查不签，装完静默无产出比报错更难排查。
        """
        return self.get('probe_mode', False)

    @probe_mode.setter
    def probe_mode(self, new_value: bool) -> None:
        self.update('probe_mode', new_value)

    @property
    def timeout_seconds(self) -> int:
        """子进程超时秒数(米游币打卡多分区时较慢, 默认 300)"""
        return self.get('timeout_seconds', 300)

    @timeout_seconds.setter
    def timeout_seconds(self, new_value: int) -> None:
        self.update('timeout_seconds', new_value)

    @property
    def popup_on_fail(self) -> bool:
        """登录态失效导致签到失败时, 弹出登录助手窗口让用户当场重新登录。

        窗口自带倒计时自动关闭, 且宿主限时等待——任何情况下都不阻塞一条龙。
        默认开启: 签到失败大多因登录态失效, 静默报错用户根本无从处理。
        """
        return self.get('popup_on_fail', True)

    @popup_on_fail.setter
    def popup_on_fail(self, new_value: bool) -> None:
        self.update('popup_on_fail', new_value)

    @property
    def popup_wait_seconds(self) -> int:
        """登录助手窗口的自动关闭倒计时秒数(默认 300, 最小 30)"""
        value = self.get('popup_wait_seconds', 300)
        return value if value >= 30 else 300

    @popup_wait_seconds.setter
    def popup_wait_seconds(self, new_value: int) -> None:
        self.update('popup_wait_seconds', max(30, int(new_value)))
