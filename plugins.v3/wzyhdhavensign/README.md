# 栖影签到（HDHaven）· MoviePilot V3 插件

针对 `https://hdhaven.com/`（栖影 HDHaven）的独立 MoviePilot V3 自动签到插件，与 `re0sign`（影巢签到）相互独立，可单独安装。

两种签到通道二选一（配置项「签到通道」）：

| 通道 | 适用场景 | 需要的凭证 |
| --- | --- | --- |
| `openapi`（默认） | 已获站点 OPENAPI 应用审核通过（个人申请需永久会员） | `hda_` 应用凭证 + `hdt_` 授权 Token |
| `telegram` | 未开通 OPENAPI，但站点已绑定 Telegram | `api_id` + `api_hash` + Telethon `StringSession` |

## 主要特性

- 官方 OPENAPI 授权：`Authorization: Bearer hdt_...` + `X-HDHaven-App-Key: hda_...`
- Telegram 命令通道：用你自己的 Telegram 账号向 `@HDHavenBot` 发送 `/checkin`，解析 Bot 回复（成功后积分、连续天数、余额）
- 每日签到 `/checkin` 与赌狗签到 `/checkin/gamble` 可选（OPENAPI 通道）
- 签到前先查 `GET /me`：刷新积分/等级展示，并避免当日已签到时的重复请求
- 失败按间隔自动重试，当日封顶；授权/配置类错误不盲目重试
- Cron 定时、仅运行一次调试、插件消息通知、本地签到记录
- 支持自定义代理与 MoviePilot 系统代理（Telegram 通道可单独配置 `tg_proxy`）

## 为什么采用 OPENAPI 而不是账号密码直登

栖影网页登录已启用两层防护：

1. **Cloudflare Turnstile 人机验证**（`/api/auth/login` 需 `turnstile_token`）；
2. **ECDSA P-256 设备证明**（浏览器 WebCrypto 生成密钥对存 IndexedDB，`/api/auth/login` 带 `X-HDH-Device-Key`，其它 `/api/` 请求带 `X-HDH-Proof` 签名）。

网页接口会拒绝非浏览器直连（`403 BROWSER_REQUIRED`），因此纯账号密码无法在 MoviePilot 后台稳定无人值守登录。官方 OPENAPI 明确支持签到，且**签到与 `GET /me` 不计入账号/应用每日调用额度**，是合规且稳定的做法。

> 另：用你提供的账号密码实测栖影登录返回「密码错误」（该密码可用于 re0.me，但栖影侧凭据不同），因此也不能直接复用影巢密码。

## 如何获取授权凭证

1. 登录 `https://hdhaven.com`，进入「OPENAPI」菜单
2. 创建/查看已审核的应用，取得 **`hda_` 应用凭证**（`X-HDHaven-App-Key`）
3. 在 `https://hdhaven.com/oauth/authorize` 用 `response_type=code`、`client_id`、回调地址、`scope=account:read checkin:write` 完成用户授权，拿到一次性授权码 `hdc_...`
4. 用应用凭证调用 `POST https://hdhaven.com/api/openapi/oauth/token` 换取长期 **`hdt_` 用户授权 Token**（`grant_type=authorization_code`）
5. 将 `hda_...` 与 `hdt_...` 填入插件配置

> 若应用登记了出口 IP 白名单，请确保 MoviePilot 出口 IP 与白名单一致；重新授权会使旧 Token 立即失效。

## 备选通道：Telegram 命令签到

站点个人设置里绑定 Telegram 并开启通知同步后，在 Telegram 里给 `@HDHavenBot` 发送 `/checkin`，Bot 会用绑定的栖影账号执行签到并回复结果（例如「✅ 签到成功！获得 5 积分、5 经验 连续签到 X 天，当前余额 Y 积分。」）。插件通过 Telethon 用户会话自动完成同样的操作，**不需要 OPENAPI 应用，也不需要永久会员**。

准备工作：

1. 确认栖影站点已绑定你的 Telegram 账号（站点个人设置 → Telegram → 绑定 + 通知同步）
2. 在 `https://my.telegram.org` 用 Telegram 账号登录 → API development tools → 创建应用，取得 `api_id` 与 `api_hash`
3. 本机运行 `hdhaven_tg_login.py` 登录生成 `StringSession`（见脚本说明），可选 `--mp-url` 一条命令写入插件并启用
4. 插件配置里「签到通道」选 **Telegram 命令**，填入 `API ID`、`API Hash`、`StringSession`；若 MoviePilot 容器访问不了 Telegram，在 `Telegram 代理` 填 `socks5://host:port` 或 `http://host:port`

注意：

- `StringSession` 等同于你的 Telegram 登录态，只保存在插件配置中，切勿提交到仓库或发给他人；可随时在 Telegram「设备」里踢掉该会话
- 你已手动在 Bot 里签到当天后再触发插件，Bot 会回复「今日已签到」，插件按已签到处理，不会重复扣减
- Telegram 对普通用户自动化发送有风控，插件默认每天只发 1 条命令；建议不要改成高频命令
- Telegram 通道只支持 `/checkin` 命令；赌狗签到等模式仅 OPENAPI 通道支持

## 接口对应

| 功能   | 接口                                    |
| ---- | ------------------------------------- |
| 账户信息 | `GET /api/openapi/v1/me`              |
| 每日签到 | `POST /api/openapi/v1/checkin`        |
| 赌狗签到 | `POST /api/openapi/v1/checkin/gamble` |

签到响应 `data` 字段：`already_checked_in`、`points`（签到后余额）、`earned`（本次得分）、`base`、`checkin_streak`、`mode`、`outcome`、`multiplier`。重复调用返回 `already_checked_in: true`，不会重复发放积分。

## 安装方式

### 方式一：插件市场添加本仓库（推荐）

插件 ID 为 `WzyHdHavenSign`（刻意不用 `HDHavenSign`：MoviePilot 市场按 ID 小写去重并只保留高版本，与第三方仓库已有的同名栖影插件会冲突，导致本插件在市场上不可见）。

- **合集仓库（推荐）**：MoviePilot → 插件市场 → 仓库保持或添加 `https://github.com/wzy631678/MoviePilot-Plugins` → 刷新后搜索「栖影签到（HDHaven）」安装
- **独立仓库**：插件市场添加 `https://github.com/wzy631678/HDHavenSign`，同样搜索「栖影签到（HDHaven）」

若刷新后仍看不到，在插件市场点「刷新」触发强制刷新索引，或重启 MoviePilot 清缓存。

### 方式二：本地安装

下载本仓库 Release 的 `wzyhdhavensign_v1.1.0.zip`，将 zip 解压后重新压缩，使 **zip 根目录直接是 `__init__.py`、`config_form.py`、`pyproject.toml`**（不要多套一层目录），再到 MoviePilot → 插件 → 本地安装上传。

> 安装时 MoviePilot 会按 `pyproject.toml` 自动安装依赖：`curl_cffi`、`telethon`、`python-socks[asyncio]`（首次安装/升级可能稍慢）。

## 配置说明

| 配置项 | 说明 |
| --- | --- |
| 启用插件 | 总开关，开启后才按 Cron 自动签到 |
| 签到通道 | `openapi`（默认）或 `telegram` |
| 应用凭证（hda\_...） | OPENAPI 应用凭证（仅 openapi 通道） |
| 用户授权 Token（hdt\_...） | OAuth 授权换取的长期 Token（仅 openapi 通道） |
| 站点地址 | 默认 `https://hdhaven.com` |
| 签到模式 | `daily` 每日签到（推荐）/ `gamble` 赌狗签到（可能扣分）；仅 openapi |
| 定时表达式 | 默认 `30 8 * * *`（每天 08:30） |
| 失败重试次数 / 间隔 | 默认 2 次 / 10 分钟；授权错误不重试 |
| 自定义代理 / 使用系统代理 | 二选一，部署环境无法直连站点时配置 |
| Telegram API ID / API Hash | my.telegram.org 申请，仅 telegram 通道 |
| Telegram StringSession | `hdhaven_tg_login.py` 生成，仅 telegram 通道 |
| Bot 用户名 / 签到命令 | 默认 `HDHavenBot` / `/checkin` |
| 等待回复秒数 | 默认 45 秒 |
| Telegram 代理 | 可选，如 `socks5://127.0.0.1:7890`；留空复用上面的代理设置 |
| 保存后立即运行一次 | 保存后马上验证授权与签到链路 |

插件还提供 `/hdh_sign` 命令与 `/signin`、`/account`、`/workbench` API。

## 隐私提示

应用凭证、授权 Token、Telegram `api_hash` 与 `StringSession` 仅保存在 MoviePilot 的插件配置中；源码不含任何账号、密码或 Token。请勿在公开仓库或聊天中粘贴完整凭证。
