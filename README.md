# nonebot-plugin-minecraft-tools

`nonebot-plugin-minecraft-tools` 是一个用于连接 Minecraft 鹊桥服务与 QQ 的
NoneBot2 插件，提供命令翻译、玩家状态监控和群内状态查询。

插件模块位于 `src/plugins/nonebot_plugin_minecraft_tools/`，由 NoneBot 的
`plugin_dirs = ["src/plugins"]` 配置自动发现。

## 功能

- 监听 `PlayerCommandEvent`，将玩家执行的命令翻译为中文后转发到 QQ 群。
- 监听 `PlayerJoinEvent` 和 `PlayerQuitEvent`，实时维护玩家状态并推送变化。
- 默认每 5 秒通过 RCON `list` 命令轮询在线人数和玩家名单。
- 轮询发现人数、名单或服务可用性变化时主动推送状态。
- QQ 消息发送失败时进入独立群队列，按顺序重试；永久失败的消息达到上限后会跳过，避免阻塞后续通知。
- 在目标 QQ 群使用 `/MC状态` 查询服务器状态。
- 使用 `/本次MC时长`、`/今日MC时长`、`/本周MC时长`、`/本月MC时长`、`/总MC时长` 查询对应周期的游玩时长；其中 `/本次MC时长` 只显示当前在线玩家。
- 使用 `/MC时长` 查询所有玩家的本次在线、今日、本周、本月和历史总时长；使用 `/MC时长 玩家名称` 查询指定玩家。
- 时长查询默认以 HTML/CSS 毛玻璃卡片图片发送，渲染失败时自动回退为文字消息。
- 每天 00:00 按机器人所在系统本地时区，向配置目标群自动发送一次 `/MC时长` 统计；没有可用服务器的群会跳过。
- 支持多个 Minecraft 服务器映射到不同 QQ 群。

## 鹊桥要求

Minecraft 服务端需要安装并连接鹊桥，同时开启以下事件订阅：

- `player_command`
- `player_join`
- `player_quit`

轮询、断线补偿和完整玩家名单依赖鹊桥允许执行 `list` 命令。如果命令执行失败或无法解析在线人数，轮询会将服务视为失效，并主动通知一次；后续恢复时再通知一次。

## 配置目标群

推荐在 `.env` 中使用统一配置：

```env
MINECRAFT_TOOL_TARGETS={"Server":[965502761]}
```

一个服务器可以转发到多个群：

```env
MINECRAFT_TOOL_TARGETS={"Server":[965502761,123456789]}
```

使用 `*` 匹配所有服务器：

```env
MINECRAFT_TOOL_TARGETS={"*":[965502761]}
```

也可以混合使用：

```env
MINECRAFT_TOOL_TARGETS={"Server":[965502761],"*":[123456789]}
```

旧配置 `MC_COMMAND_FORWARD_TARGETS` 仍然兼容，但建议逐步迁移到新名称。

如需关闭玩家状态监控，但保留命令翻译转发：

```env
MINECRAFT_MONITOR_ENABLED=false
```

轮询间隔默认是 5 秒，可在 `.env` 中设置（最小 1 秒）：

```env
MINECRAFT_POLL_INTERVAL=5
```

该间隔也用于 QQ 消息发送失败后的重试等待。修改后需要重启机器人。

## 时长图片卡片

时长查询使用 `nonebot-plugin-htmlrender` 的 Playwright 后端，将 HTML/CSS 模板渲染为
压缩 JPEG 图片后通过 OneBot V11 发送。卡片会从 `templates/playtime/backgrounds/`
中随机选择竖向背景图，
并按统计周期分组，以横向占比条展示玩家时长排名；模板位于 `templates/playtime/`，
可以直接调整毛玻璃、颜色、圆角、字体和布局。

本地环境安装依赖后，还需要安装 Chromium：

```powershell
conda run -n nonebot python -m playwright install chromium
```

Docker 构建流程会自动安装 Chromium 及中文字体。图片渲染异常时不会影响时长查询，
插件会保留原有文字格式作为降级结果。

## 轮询与可靠发送

- 首次成功轮询只建立状态基线，不会在机器人正常启动时额外刷屏。
- 首次轮询即发现服务失效时会主动发送一次告警。
- 服务从可用变为失效、从失效恢复，都会分别主动通知一次。
- 在线人数或玩家名单与上一次状态不同时，会发送最新人数和名单。
- 加入、退出事件的通知同样进入可靠发送队列；即使 QQ 暂时断线，恢复后仍会继续发送。
- 适配器重连时会忽略重复投递的玩家退出事件，以及短时间内连续出现的相同消息，避免旧通知反复刷屏。
- 每个 QQ 群使用独立队列，一个群发送失败不会阻塞其他群或 Minecraft 状态轮询。
- 每个群的内存队列最多保留 500 条消息；单条消息连续失败 60 次后会记录错误并跳过，避免永久失败导致队列无限增长。
- 队列保存在当前进程内，正常网络波动不会丢失；如果机器人进程被强制结束，尚未发送的内存队列无法跨进程恢复。

## 独立配置文件

也可以通过环境变量指定 JSON 文件：

```env
MINECRAFT_TOOL_CONFIG=config/minecraft_targets.json
```

文件格式：

```json
{
    "Server": [965502761],
    "*": [123456789]
}
```

旧配置 `MC_COMMAND_FORWARD_CONFIG` 同样保持兼容。

## 命令翻译

翻译规则位于同目录的 `command_translations.json`。

- JSON 键为命令前缀，无需包含开头的 `/`。
- 匹配时优先使用最长前缀。
- 模板占位符按照完整命令的词序号取值。
- 匹配失败时只发送命令名；命令参数会被隐藏，避免认证插件密码或其他敏感信息泄露到 QQ 群。

示例：

```json
{
    "op": "授予 {1} 管理员权限",
    "gamemode survival": "切换游戏模式为生存模式",
    "whitelist add": "添加 {2} 到白名单"
}
```

对于命令 `whitelist add Steve`：

```text
{0}=whitelist
{1}=add
{2}=Steve
```

## 通知效果

```text
📈 Steve 加入了服务器
👥 当前在线：2 人
🎲 玩家：Alex, Steve
```

玩家退出时会在通知最后显示本次游玩时长：

```text
📉 Steve 离开了服务器
👥 当前在线：1 人
🎲 玩家：Alex
本次游玩时长：1小时23分0秒
```

查询效果：

```text
🟢 服务可用
👥 当前在线：2 人
🎲 玩家：Alex, Steve
```

游玩时长查询效果：

```text
🎮 Steve
本次在线时长：1小时23分0秒（在线中）
今日总时长：3小时10分0秒
本周总时长：12小时45分0秒
本月总时长：1天4小时2分0秒
总时长：4天0小时18分0秒
```

游玩时长按服务器和玩家分别统计，并持久化到项目根目录的
`data/minecraft_tools/playtime.db`。今日按本地时区当天计算，本周从周一开始，
本月按自然月计算。机器人重启后，无法得知重启期间的真实上下线时刻；重新观测到
玩家在线时会开启新的会话。

服务器无法连接时：

```text
🔴 服务无法连接
```

轮询检测到服务失效及恢复时：

```text
🔴 Minecraft 服务连接失效
```

```text
🟢 Minecraft 服务已恢复
👥 当前在线：1 人
🎲 玩家：Steve
```

## 注意事项

- 玩家加入、退出 matcher 使用 `priority=3`、`block=True`，避免 `mcqq` 重复发送加入和退出通知；其他 Minecraft 事件不会被阻断。
- 多服务器配置中的服务器名称应与鹊桥事件的 `server_name` 一致。
- 如果只有一个 Minecraft 服务器，查询功能会自动匹配唯一的连接。
- 修改环境变量或翻译 JSON 后，建议重启 QCraftBridge。
