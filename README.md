# 米游社签到（mys_checkin）

一条龙运行时顺便完成米游社每日签到，全程不操作游戏（纯网络请求，子进程托管）。

## 功能状态对账

| 功能 | 状态 | 说明 |
|---|---|---|
| 游戏签到 | ✅ 实机验证 | 2026-11-06 实机通过（含日志编码修复） |
| 米游币打卡 / 库街区 | ✅ 已实现 | 随签到链路执行 |
| GUI 配置页 | ✅ 实机验证 | 2026-11-08 实机通过：设置页内手机号验证码登录 + 签到选项 |
| 三态结果上报 | ✅ 实机验证 | 2026-11-30：完成/未启用跳过/失败分开报，未启用不再冒充「完成」（实机探测通过） |
| 失败弹窗协助登录 | ✅ 组件级验证 | 2026-11-30：登录态失效时弹出独立登录助手，倒计时自动关闭不阻塞一条龙；登录成功自动重签。端到端待链路实跑观察 |

![设置页](mys_checkin/assets/ui/setting_page.png)

![cover](mys_checkin/assets/ui/cover.png)

## 功能

- **游戏签到领福利**：绝区零 / 原神 / 崩坏:星穹铁道 / 崩坏3，自动识别全部已绑定角色
- **米游币打卡**：多分区打卡，自动统计收益（可在工具配置关闭）
- **可选库街区**：鸣潮 / 战双帕弥什每日补给（默认关闭，需单独登录后才可开启）
- **当日防重签**：state.json 按天记录，同一天重复运行直接跳过
- **免维护续期**：cookie_token 过期自动用 stoken 续期

## 内核

[vendored checkin.py](mys_checkin/vendor/checkin.py) 来自 [Maratrain/DailyCheckIn](https://github.com/Maratrain/DailyCheckIn)（MIT License），单文件、仅依赖 `requests`（随基座环境自带）。版本基线见 `mys_checkin/vendor/README.md`，上游更新后替换该文件即可。

## 首次使用（只需一次登录）

两种登录入口：

- **GUI 设置页（推荐）**：一条龙列表 → 米游社签到卡片右侧「设置」→ 扫码登录（生成二维码用米游社 App 扫一扫）或输入手机号 + 短信验证码登录。登录后可在同一页面勾选签到游戏、开关米游币打卡、退出登录。
- **CLI 交互**：

```bash
python mys_checkin/mys_login.py           # 输入手机号 -> 收码 -> 输入 6 位验证码
python mys_checkin/mys_login.py status    # 核对登录态与权限
```

登录状态存储在 `mys_checkin/vendor/config.json`（含 stoken 等凭据，**已被 .gitignore 排除，不会提交**）。

### 扫码 vs 短信：权限差异（2026-12 更新）

- **游戏签到**只需要 `cookie_token`。2026-11-20 起米哈游停用了 stoken 兑换 cookie_token 的接口（-464），但插件已内置**全自动续签**：stoken 以米游社 App 身份程序自扫网页端登录票据（scanQRLogin + confirmQRLogin），Set-Cookie 直接下发 cookie_token_v2，无需任何人工操作（对齐内核上游 Maratrain/DailyCheckIn 8329e74）。
- **米游币打卡**需要完整权限 `stoken`。2026-09 起扫码（App 通道）换来的 stoken 被降权，米游币打卡会报无权限；**短信登录拿到的才是完整权限**。扫码 web 通道默认不补发 stoken，米游币打卡依赖已有 stoken 存活。
- 结论：**游戏签到坏了就扫码**；**米游币打卡失效时用短信登录**。两者不冲突，GUI 里两条路都有。

### 隐私

- 手机号只在本次进程内存里使用：**不进命令行参数**（避免 shell 历史与进程列表泄露）、**不写入 config.json**
- 终端回显只保留前 3 位，其余位一律不打印
- `config.json` 只存 stoken / uid / mid / device_id 等凭据，且已被 `.gitignore` 排除
- 发送验证码若被人机验证拦下（retcode `-3101`），去 [user.mihoyo.com](https://user.mihoyo.com/#/login) 用同一手机号过滑块并点「获取验证码」（**不要点登录**），把收到的 6 位码输回插件即可，登录照样能完成

> 只想要游戏签到、不想开米游币：把 `config.json` 的 `mihoyo.bbs_checkin` 设为 `false`。短信登录具备完整权限，开着也不会失败，纯粹是省掉几次请求。

> 需要库街区（鸣潮 / 战双）或微博超话：这两个跟米游社是独立账号，插件自带的 `mys_login.py` 只管米游社。要用就走上游完整交互入口 `python mys_checkin/vendor/checkin.py login`（里面会问库街区和微博），登录后再把 `config.json` 里 `kuro.enabled` / `weibo.enabled` 设为 `true`。

## 配置

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| probe_mode | 关 | 打开后只运行 `checkin.py test` 查询登录/签到状态，不真实签到。仅用于排查，长期开着等于没签 |
| timeout_seconds | 300 | 子进程超时（米游币多分区打卡较慢，可调大） |
| popup_on_fail | 开 | 签到失败且属登录态问题时，弹出独立登录助手窗口让用户当场重登；窗口倒计时自动关闭 + 宿主限时等待，双保险不阻塞一条龙；登录成功自动重签（probe 模式只重跑探测） |
| popup_wait_seconds | 300 | 登录助手窗口倒计时秒数（最小 30） |

米游币开关、签到游戏列表、失败弹窗开关均可在 **GUI 设置页**直接调整；库街区 / 微博等其余开关在 `mys_checkin/vendor/config.json` 中调整（`kuro.enabled`、`weibo.enabled`）。

## 运行结果

每次运行写入 `.debug/mys_checkin/last_run.json`（状态、退出码、逐模块明细、state 快照）；内核另写 `mys_checkin/vendor/last_result.json`（结构化三态结果，供弹窗判定 need_relogin）。签到明细见运行日志中 `[checkin]` 前缀行。

## 风险说明

- 凭据（stoken/cookie）保存在本机 `mys_checkin/vendor/config.json`，请勿外传
- 签到接口由上游工具维护，米哈游风控变化时需跟进上游更新
- 本插件不读取、不上传任何游戏内数据

## 更新记录

- **0.4.3**：二维码渲染不再依赖用户环境——`qrcode` 库（MIT）随发布包 vendor 分发（`vendor/qrcode`），修复部分用户「找不到二维码组件导致二维码不能显示」；兜底展示改为可选中输入框 + 「复制链接」按钮（原链接样式不可复制且被截断）
- **0.4.2**：`plugin.json` 摘要与 README 更新记录对齐 0.3.x/0.4.x 实际能力（扫码登录、全自动续签）
- **0.4.1**：修复跳过路径误入失败协助节点——「今日已完成」跳过时误报「子进程超时或启动失败」并中断一条龙；失败协助只在真正失败时进入，失败汇总也落盘
- **0.4.0**：全自动续签——移植内核上游（Maratrain/DailyCheckIn `8329e74`）stoken 驱动网页端扫码链路（scanQRLogin+confirmQRLogin 程序自扫），cookie_token 过期自动续期免人工，适配 2026-12 官方停用兑换接口（-464）；device_fp 改服务器签发并缓存；请求重试日志脱敏 stoken/cookie
- **0.3.3**：请求重试日志脱敏（异常 URL 曾带 stoken 全文落盘，违反隐私铁律）
- **0.3.2**：修复扫码卡片被框架定高 50px 裁剪、二维码显示成横条无法扫（卡片单独加高 240）
- **0.3.1**：修复设置页打不开（`FluentIcon.TIMER` 在当前 qfluentwidgets 不存在）；GUI 新增扫码登录卡片（人工兜底）；内核识别兑换接口退役码（-464/-5300/1002）不再无效重试；扫码改 miyoushe web 通道直接下发 cookie_token_v2；修复 device_id 为空导致请求头失效

- **0.2.0**：新增 GUI 设置页（`mys_checkin_app_setting.py` + `mys_checkin_setting_interface.py`）：一条龙列表内直接手机号验证码登录/退出登录、勾选签到游戏、开关米游币打卡；号码不落盘不进配置，登录与配置复用同一 vendored 内核。2026-11-08 实机验证通过（入口：一条龙运行 → 米游社签到卡片右侧齿轮）

- **0.1.4**：登录模块与文档中的号码回显统一为省略号形式

- **0.1.3**：封面改为红紫金配色并统一到 `assets/ui/cover.png`（与其余插件同版式同路径：左侧标题栏 + 右侧环形主体），logo 一并移入 `assets/ui/`

- **0.1.2**：新增 `mys_login.py` 登录入口，只做手机号验证码登录（号码不落盘、不进命令行参数、回显省略），README 与摘要同步收敛为「仅手机号登录」；移除打包内冗余的 `assets/cover.png`
- **0.1.1**：新增封面与透明 logo；README 补充「扫码 vs 短信」权限差异与 `bbs_checkin` 联动说明；`probe_mode` 默认改为关闭（原默认打开会导致装完只查不签、静默无产出）
- **0.1.0**：首版，vendored DailyCheckIn 内核，probe 默认开，state 防重签

## 许可

- 本插件：见 [LICENSE](LICENSE)（GPL-3.0）
- vendored checkin.py：MIT License（见 mys_checkin/vendor/LICENSE）
