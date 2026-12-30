# 栖影签到（HDHaven）· MoviePilot V3 插件

针对 `https://hdhaven.com/`（栖影 HDHaven）的独立 MoviePilot V3 自动签到插件，基于站点**官方 OPENAPI v2.5.0**，与 `re0sign`（影巢签到）相互独立，可单独安装。

## 主要特性

- 官方 OPENAPI 授权：`Authorization: Bearer hdt_...` + `X-HDHaven-App-Key: hda_...`
- 每日签到 `/checkin` 与赌狗签到 `/checkin/gamble` 可选
- 签到前先查 `GET /me`：刷新积分/等级展示，并避免当日已签到时的重复请求
- 失败按间隔自动重试，当日封顶；授权/配置类错误不盲目重试
- Cron 定时、仅运行一次调试、插件消息通知、本地签到记录
- 支持自定义代理与 MoviePilot 系统代理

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

下载本仓库的 `wzyhdhavensign_v1.0.1.zip`，将 zip 解压后重新压缩，使 **zip 根目录直接是 `__init__.py`、`config_form.py`、`pyproject.toml`**（不要多套一层目录），再到 MoviePilot → 插件 → 本地安装上传。

## 配置说明

| 配置项                  | 说明                                    |
| -------------------- | ------------------------------------- |
| 启用插件                 | 总开关，开启后才按 Cron 自动签到                   |
| 应用凭证（hda\_...）       | OPENAPI 应用凭证                          |
| 用户授权 Token（hdt\_...） | OAuth 授权换取的长期 Token                   |
| 站点地址                 | 默认 `https://hdhaven.com`              |
| 签到模式                 | `daily` 每日签到（推荐）/ `gamble` 赌狗签到（可能扣分） |
| 定时表达式                | 默认 `30 8 * * *`（每天 08:30）             |
| 失败重试次数 / 间隔          | 默认 2 次 / 10 分钟；授权错误不重试                |
| 自定义代理 / 使用系统代理       | 二选一，部署环境无法直连站点时配置                     |
| 保存后立即运行一次            | 保存后马上验证授权与签到链路                        |

插件还提供 `/hdh_sign` 命令与 `/signin`、`/account`、`/workbench` API。

## 隐私提示

应用凭证与授权 Token 仅保存在 MoviePilot 的插件配置中；源码不含任何账号、密码或 Token。请勿在公开仓库或聊天中粘贴完整凭证。
