# Depth Studio 魔力转盘每日一抽

MoviePilot V3 插件：每日自动完成 Depth Studio 签到检查，并在魔力转盘可抽时自动抽奖一次。

## 功能

- 从 MoviePilot「站点管理」中读取 `dstudio.me` 的 Cookie 与 User-Agent，无需在插件内填写账号密码。
- 每日按站点规则先确认签到；未签到且开启「未签到时自动签到」时提交签到表单并复核状态。
- 仅当 `magic-wheel.php` 处于 `ready` 状态时，读取当次页面生成的抽奖票据表单并单次 POST；`won` 状态直接跳过，保证每日仅一抽。
- 校验返回 JSON 的 `slot` 字段，并再次 GET 页面复核中奖结果后发送通知。
- 支持定时服务与手动命令 `/dstudiowheel`，线程锁防止并发重复提交。

## 安装

在 MoviePilot 插件市场添加插件源：

```
https://github.com/wzy631678/DStudioWheel
```

安装 **Depth Studio 魔力转盘每日一抽** 并启用即可。

## 配置

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| 启用插件 | 关 | 打开后注册每日定时任务 |
| 未签到时自动签到 | 开 | 当天未签到时先自动签到再抽奖 |
| 发送结果通知 | 开 | 中奖、手动触发或出错时推送通知 |
| 立即运行一次 | 关 | 保存后立刻执行一次，执行后自动复位 |
| 每日执行时间 | `10 0 * * *` | 五段 Cron，按 MoviePilot 时区（默认 Asia/Shanghai）执行；站点每日 0 点重置 |
| 站点域名 | `dstudio.me` | 读取该域名的 MoviePilot 站点配置 |
| 覆盖 Cookie | 空 | 一般留空，自动使用站点管理中的 Cookie |
| 自定义 User-Agent | 空 | 留空使用站点配置或内置 UA |
| 使用网络代理 / 代理地址 | 关 / 空 | 按需配置 |

## 手动命令

在 MoviePilot 对话或命令入口发送：

```
/dstudiowheel
```

即使当天已抽过，也会安全地跳过，不会重复提交。

## 注意事项

- 请先在 MoviePilot「站点管理」中添加并保活 `https://dstudio.me` 的 Cookie；Cookie 失效时插件会提示更新。
- 站点文案说明「每天按站点时间 0 点重置，未使用的机会不累积，补签不赠抽奖次数」，因此默认在 0 点 10 分执行。
- 插件不保存账号密码；仅复用 MoviePilot 已维护的站点会话。
