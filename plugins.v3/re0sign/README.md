# 影巢签到（RE0）· MoviePilot V3 插件

参照 `JinxJie/MoviePilot-Plugins` 的 `plugins.v3/dian115sign`（癫影签到·焕新版 V3）架构实现，针对 `https://re0.me/`（影巢 / HDHive）当前站点链路适配。

## 主要特性

- 账号密码自动登录（Next.js Server Action），自动缓存 Cookie 并在过期时续期；也支持手动粘贴 Cookie
- 每日签到（普通，稳定 4~10 积分）与赌狗签到（高波动，可能扣分）可选
- 失败按设定间隔自动重试，当日封顶；凭据错误/403 不盲目重试
- 支持自定义代理与 MoviePilot 系统代理（`curl_cffi` 浏览器 TLS 指纹，缓解 Cloudflare 403）
- Cron 定时、仅运行一次调试、插件消息通知、本地签到记录与个人中心积分展示
- 提供 `/signin`、`/account`、`/workbench` API 与 `/re0_sign` 命令

## 为什么不用老的 `/api/customer/user/checkin`

2026 年底影巢已上线客户端安全签名机制（`X-HDH-Enc`、`/api/public/security/session/handshake` + WASM 动作证明）：
直接调用 `/api/customer/user/checkin` 会返回 `401 {"code":"missing_signature","message":"请求签名缺失"}`。

本插件使用与网页用户菜单完全一致的 Server Action：
- 登录：`POST /login`，`next-action: 6085ed05de05b0e7642ffa8a208c27307d4dae3601`，
  body `[{"username":"...","password":"<base64>","password_transport":"base64"}, "/"]`
- 签到：`POST /`，`next-action: 4035ea1f3d636dc87ddf10196c2103e4c8b9d442c2`，
  body `[false]`（每日签到）或 `[true]`（赌狗签到）

插件每次运行会优先从 `/login` 与 `/_next/static/chunks/...` 动态解析最新 `next-action`，解析不到再退回以上已验证 ID；也可在高级设置中手动覆盖。

## 关于 IP 限制

影巢公告说明「常态化屏蔽大陆 IP」。请确保 MoviePilot 运行环境具备可用的海外代理出口：
- 推荐：在插件「自定义代理」填写 `http://127.0.0.1:7897` 之类的代理地址
- 或：打开「使用系统代理」，并在 MoviePilot 设置 → 系统 → 代理服务器中配置
- 未配置有效代理时常见现象为 Cloudflare 403（Ray ID 页面）

## 安装方式

### 方式一：直接放入 MoviePilot 插件目录

将 `re0sign/` 整个目录复制到 MoviePilot 的 `plugins/` 目录下，重启 MoviePilot，在插件管理中启用「影巢签到（RE0）」。
依赖 `curl_cffi>=0.7.0`（MoviePilot 会按 `pyproject.toml` 安装；或手动 `pip install curl_cffi`）。

### 方式二：作为第三方插件仓库

MoviePilot → 插件市场 → 仓库 → 添加 `https://github.com/wzy631678/MoviePilot-Plugins`，刷新后搜索「影巢签到（RE0）」安装即可。

该仓库中的对应位置：

```
package.v3.json               # 已注册 Re0Sign 条目
plugins.v3/re0sign/__init__.py
plugins.v3/re0sign/config_form.py
plugins.v3/re0sign/pyproject.toml
plugins.v3/re0sign/README.md
```

## 配置说明

| 配置项 | 说明 |
|---|---|
| 启用插件 | 总开关，开启后才按 Cron 自动签到 |
| 用户名或邮箱 / 登录密码 | 推荐；自动登录并缓存会话，过期自动续期 |
| 手动 Cookie | 可选；填写后优先于账号密码，需包含 `token`、`hdh_uid`、`hdh_sa_token` |
| 站点地址 | 默认 `https://re0.me` |
| 签到模式 | `daily` 每日签到（推荐）/ `gamble` 赌狗签到（可能扣分） |
| 定时表达式 | 默认 `30 8 * * *`（每天 08:30） |
| 失败重试次数 / 间隔 | 默认 2 次 / 10 分钟 |
| 自定义代理 / 使用系统代理 | 二选一，site 屏蔽大陆 IP，强烈建议配置 |
| 登录 / 签到 Action ID | 高级项，留空自动解析 |
| 立即运行一次 | 保存后马上测试一次签到链路 |

## 隐私提示

密码与 Cookie 仅保存在 MoviePilot 的插件配置/插件数据中；源码不含任何账号密码。请勿在公开仓库或聊天中粘贴完整 Cookie 与 Token。
