# TRPG 后端（A 部分）

与 B、C 开发人员联调时，请优先阅读 [模块联调接口规范](INTEGRATION.md)。HTTP API 已更新至 1.1，包含模组校验和发布、选角、类型化响应、按操作编号获取结构化事件等接口。

Python 后端负责剧本配置、AI 规则编译、多人角色、骰点结算、NPC 对话、主持叙事和 SQLite 存档。命令行与 HTTP 接口使用同一套游戏状态及规则引擎。

## 启动与测试

在 `backend` 目录执行以下 PowerShell 命令。

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py --offline --difficulty normal
.\.venv\Scripts\python.exe -m uvicorn api:app --host 127.0.0.1 --port 8000
.\.venv\Scripts\python.exe -m pytest tests -q
```

如果虚拟环境尚未创建，先执行 `python -m venv .venv`。联网模式读取 `.env` 中的 `DEEPSEEK_API_KEY` 和可选的 `DEEPSEEK_MODEL`；离线模式使用已缓存的规则。真实联网生成可能消耗模型额度。

HTTP 服务启动后，可在 [接口文档](http://127.0.0.1:8000/docs) 直接查看和测试接口。对于本机网页开发，默认允许 3000 和 5173 端口的 localhost/127.0.0.1 来源，可通过 `TRPG_CORS_ORIGINS` 设置逗号分隔的允许来源。

## 前端通信

统一使用 JSON。`gameId` 为自动存档名，`revision` 为当前状态版本。每次修改游戏的请求均携带上一步返回的 `revision` 作为 `expectedRevision`，涉及角色操作时携带明确的 `playerId`。旧版本请求返回 HTTP 409，前端重新获取游戏状态即可。服务端会校验检定 ID、骰子数量、骰点范围和待投骰的角色，并拒绝重复提交。

| 方法与路径 | 示例请求体 |
| --- | --- |
| `GET /health` | 无 |
| `GET /modules` | 无 |
| `GET /games` | 无 |
| `POST /games` | `{"moduleId":"general_rules_test","difficulty":"normal","offline":true}` |
| `GET /games/{gameId}` | 无 |
| `POST /games/{gameId}/actions` | `{"expectedRevision":3,"playerId":"p1","actionId":"test_team"}` |
| `POST /games/{gameId}/actions` | `{"expectedRevision":3,"playerId":"p1","text":"我想协作开启机关"}` |
| `POST /games/{gameId}/dice` | `{"expectedRevision":5,"playerId":"p2","checkId":"实际检定ID","rolls":[4]}` |
| `POST /games/{gameId}/items` | `{"expectedRevision":3,"playerId":"p1","itemId":"kit","targetId":"p2"}` |
| `POST /games/{gameId}/talk` | `{"expectedRevision":3,"playerId":"p1","npcId":"keeper","text":"请告诉我机关的秘密"}` |
| `POST /games/{gameId}/round` | `{"expectedRevision":3,"playerId":"p1"}` |
| `POST /games/{gameId}/mode` | `{"expectedRevision":3,"offline":false}` |
| `POST /games/{gameId}/resume` | `{"expectedRevision":3}` |
| `POST /games/{gameId}/save` | `{"expectedRevision":3,"slot":"backup"}` |

`POST /games` 也支持直接传入 `module` JSON 对象（代替 `moduleId`），供剧本编辑器集成。模块内的规则 ID 和节点引用需先符合配置格式。新增 `selectedRoleIds`（选角顺序对应座位）及 `moduleVersion`（避免选择时模组被更新）。完整字段、模组 JSON Schema 与事件重放方式见联调接口规范。

响应包含当前节点、角色属性与背包、可选行动、场景内 NPC、公开线索、游戏版本和最近的 KP 回复。行动响应的 `result.message` 是本地结算记录，`lastNarration` 是叙事文字。前端应优先使用 `result.check`、`players`、`node` 和 `pendingCheck` 等结构化状态。

多人检定时，根据 `pendingCheck.waiting` 确定仍需投骰的玩家，根据 `diceCount` 和 `diceSides` 生成相应骰子；每个玩家提交一次包含全部该玩家骰点的 `rolls` 数组。若剧本用到实体 3D 尚未支持的骰面，可由前端提供虚拟投骰。游戏状态存在 SQLite 中，重启服务后仍可通过原游戏 ID 获取。AI 断线后可切换联网模式并调用 `resume` 重试上一轮叙事，已提交的规则结果不会重复执行。

本接口面向同一台围屏设备的本地客户端，面板需绑定正确的游戏角色 ID。单进程中同一局只处理一个修改请求，正在处理时返回 HTTP 409。其他游戏以及当前游戏的状态和历史读取仍可继续。SQLite 版本校验阻止旧存档覆盖新存档。如扩展到远程客户端需另行实现玩家身份认证。

### P0 主持流程与恢复

- AI 行动规划根据当前授权行动、场景、角色、目标及近期讨论提出结构化行动。行动不明确时返回本地追问；协作检定和目标角色由已有规则校验。KP 叙事和 NPC 对话经过本地结构/关键词检查及单独的模型语义复核。无法通过复核时使用本地回复；隐藏线索由本地条件控制，模型无法修改真实状态。
- `GET /games/{gameId}/history?offset=0&limit=50` 返回按时间顺序分页的对话（`playerId`、`npcId`、`nodeId` 为回复时所在场景、`timestamp`、`text`、`narration`、`result`）。可按 `playerId`、`npcId` 过滤。旧存档没有的字段返回 null。历史玩家原文保存在本地，公共接口及模型输入会隔离未解锁线索。NPC 回忆仅检索该 NPC 的对话，KP 使用已确认事件摘要、近况、相关历史和参与度提示。
- `pendingIntent` 表示行动意图仍在识别，尚未执行任何检定或结算。模型识别或复核中断时，请首先获取最新 `revision`，使用 `/mode` 切回联网，再 `POST /games/{gameId}/resume`（`expectedRevision`）。若要立即离线继续，可 `POST /games/{gameId}/cancel-intent` 再选择当前显式行动。CLI 对应 `/retry`、`/cancel-intent`。一次请求只会结算一次；已完成的结果先持久化，再生成叙事。
- 新剧本首次规则编译如果断网且没有缓存，开团会失败，待联网后可重新提交相同剧本。已开团的规则及物品定义存放于存档内，断网无需重新解析。最近一轮 AI 叙事失败可以恢复；如果继续本地游戏，已经完成的本地叙事作为历史保留。
- 联网调用采用 15 秒请求超时，独立复核会增加模型调用次数。防护仍需结合真实模型对抗测试和完整的剧本隐藏线索配置。

## 剧本规则配置

`ruleDefinitions` 和 `eventDefinitions` 中的自然语言由 AI 编译成有类型约束的 DSL。新编译流程先执行结构校验和有限范围模拟，再调用 AI 进行独立语义复核；校验失败时至多尝试重新生成三次。旧规则缓存仍可直接离线使用，并重新经过本地校验。

剧本作者可为检定规则填写确定性的验收样例。示例（角色基础力量5、体力10）：

```json
{
  "id": "strength_gate",
  "name": "力量机关",
  "text": "投掷 D8，骰点加两倍力量达到15则成功并扣1体力，否则扣3体力。",
  "examples": [
    {"actor":"p1","rolls":{"p1":[4]},"expectedBranch":"failure","expectedAttributes":{"p1":{"stamina":7}}},
    {"actor":"p1","rolls":{"p1":[5]},"expectedBranch":"success","expectedAttributes":{"p1":{"stamina":9}}}
  ]
}
```

`actor`、`target`、`rolls` 的键和 `expectedAttributes` 的键可使用剧本角色名或 `p1` 等玩家 ID。样例以开团的基础角色状态运行，检查检定分支和直接属性效果。有限模拟与模型复核不能穷尽所有历史状态，关键机制建议填写样例。

### 自由行动与 NPC

节点可增加 `freeRuleIds`，例如 `["lowest_attack"]`。AI 可根据行动描述选择这些已编译规则，系统生成同节点自由检定；每条自由检定在该节点只能成功结算一次，失败未发放奖励时允许重试。默认目标为自己，前端也可明确指定目标。CLI 可直接输入 `p1:free_check:lowest_attack -> p2`。

NPC 配置放在模块的 `npcs` 中，`nodeIds` 指定所在节点，`knownClues` 指定知道的线索，`trustFlags` 与 `minTrust` 指定对话披露条件。隐藏线索可增加 `revealByNpc` 指定披露者；满足剧情条件后仍需与该 NPC 对话。AI 仅接收该角色可披露的线索。`/talk p1 keeper 询问机关` 可测试 NPC 对话。

新版 `dsl_minimum_test.json` 包含自由检定和 NPC 信任、解锁示例。`general_rules_test.json` 包含团队检定、多分支和回合事件。默认 `roundPolicy` 为 `party_actions`，首回合后需所有玩家完成行动或参与检定才能开始下一回合。确需自由推进回合的剧本可配置 `manual`。

KP JSON 输出包括当前场景标识、氛围描写及可建议的行动 ID；待骰点期间使用本地提示。NPC 使用独立的结构化对白。真正的属性、条件、奖励、剧情和线索变化由程序结算。


### 奖励领取范围

行动的 `rewardPolicy` 支持 `game`（全局一次）、`player`（每玩家一次）、`round`（每回合一次）、`player_round`（每玩家每回合一次）和 `repeatable`（明确允许重复）。同一 `rewardId` 可用于多个节点或动作的同一奖励，且须指定一致的有限领取范围。例如：

```json
{
  "id": "take_key",
  "name": "领取钥匙",
  "targetNode": "hall",
  "result": "你收好钥匙。",
  "rewardId": "ruin_gate_key",
  "rewardPolicy": "game",
  "effects": [{"itemId": "key", "operation": "gain", "quantity": 1}]
}
```

有物品 `gain` 效果的行动默认全局一次，包括引用规则的结果分支。设计上可反复获得的物品须显式使用 `repeatable`。属性恢复、积分、Buff 和事件规则可能是正常可重复机制，剧本作者应对一次性奖励明确指定领取范围。`once: true` 的检定失败且未领取奖励时可重试；确需失败即耗尽机会时设 `onceOnFailure: true`。奖励记录与检定、背包、节点进度一起原子存档。接口中 `actions[].rewardClaimedBy` 列出当前领取范围内已被限制的玩家 ID。

### 验证

执行 `python -m pytest tests -q` 可运行原有规则测试及 P0 回归测试，覆盖直接诱导、结构化意图与语义复核、100 轮历史及 NPC 独立记忆、识别/复核阶段断线与重启恢复、奖励范围及旧存档迁移、多局并发读取。模型调用使用可控测试替身；真实联网另行使用临时 SQLite 存档完成冒烟测试。
