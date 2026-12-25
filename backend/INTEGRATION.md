# A、B、C 模块联调接口规范

当前接口版本为 1.1。Python FastAPI 后端使用 HTTP 和 UTF-8 JSON，游戏状态由 A 结算并持久化。以下接口适用于本机单进程围屏客户端。

## 1. 启动和接口文档

在 `backend` 目录运行：

```powershell
.\.venv\Scripts\python.exe -m uvicorn api:app --host 127.0.0.1 --port 8000
```

- 服务地址为 `http://127.0.0.1:8000`。
- `GET /health` 检查连接，浏览器打开 `http://127.0.0.1:8000/docs` 查看 Swagger 接口文档。
- `GET /openapi.json` 提供请求、响应和错误类型。`GET /modules/schema` 提供完整模组 JSON Schema。
- 既有测试模组从 `data/modules` 加载。初次联调推荐使用 `ruins_001`（D6 石门）、`general_rules_test`（多人协作和多分支检定）、`dsl_minimum_test`（NPC、目标、线索）、`save_recovery_test`（物品、Buff）。`offline: true` 可用已有规则缓存完成本地测试。
- 网页前端默认允许本机 3000、5173 端口；额外来源通过 `TRPG_CORS_ORIGINS` 配置。跨电脑访问需要另行确认网络、身份认证及部署方式，当前默认本机服务。

## 2. B：剧本编辑与模组交付

B 维护原始剧本和可编辑的完整 JSON，A 提供校验、规则编译及运行服务。原有 JSON 格式继续兼容，详细格式见 [模组示例](data/modules/ruins_001.json)。新增字段均为可配置字段。

| 接口 | 请求及用途 |
| --- | --- |
| `GET /modules/schema` | 完整模组 JSON Schema，供编辑器构建表单和校验 |
| `POST /modules/validate` | `{ "module": {完整模组} }`，只做静态校验，返回 `valid`、`issues`、`warnings`、模组摘要 |
| `POST /modules/prepare` | `{ "module": {完整模组}, "offline": true }`，校验、加载或编译规则与物品机制，返回 `prepared`、`compiledRules`、`compiledLifecycle`、`diceSides` 和警告，不创建游戏 |
| `POST /modules` | `{ "module": {完整模组} }`，发布新模组，保存至 `data/modules/{id}.json` |
| `GET /modules` | 获取模组摘要列表 |
| `GET /modules/{moduleId}` | 获取单个模组摘要，包含版本、人数组合、角色、初始属性、初始物品、难度 |

`prepare` 的 `offline: true` 只使用已有规则缓存。新模组的自然语言规则需要联网编译时传 `offline: false`，编译结果会缓存。静态分支检查包含节点引用、起点可达性、是否存在结局以及各节点是否存在通向结局的路径。剧情条件、物品、属性、NPC 信任等动态约束仍需通过试玩验证。

### 版本和角色配置

在既有完整模组中可添加以下字段（该段为字段示例，并非单独可开团的完整模组）：

```json
{
  "moduleVersion": "1.0",
  "minPlayers": 2,
  "maxPlayers": 3,
  "roles": ["侦探", "医生", "考古学家"],
  "roleDescriptions": {"医生": "擅长急救与药物辨识"}
}
```

缺省版本为 `1`；缺省人数固定为 `roles` 的长度。要允许角色子集，请配置适当的 `minPlayers`、`maxPlayers` 并确保关键剧情不依赖缺席角色。角色 ID 由剧本 `roles` 的原始顺序稳定映射为 `p1`、`p2`、`p3` 等。选角顺序只决定座位排列，选取子集时 ID 保持稳定。

更新已发布模组时，提供 `expectedVersion` 等于服务端现有版本，并修改 `module.moduleVersion`。例如当前为 `1.0`，更新时提交 `expectedVersion: "1.0"` 和 `moduleVersion: "1.1"`。不匹配返回 HTTP 409。已开团游戏沿用开团时完整模组及规则快照。

模组列表和玩家详情只返回公开摘要；B 的编辑器可读取自己维护的本地原始 JSON。未知字段会被报告为格式错误。隐藏线索必须按 `hiddenClues`、`protectedTerms` 与解锁条件配置，不应把秘密写入公开 ID。

### B、C 共同约定资源 ID

资源映射可在模组内配置，值为 C 能识别的逻辑资源标识（例如 Unity Addressables 键、Prefab 名称或网页资源键）。实际资源文件由 C 维护。

```json
{
  "resources": {
    "scenes": {"scene_hall": "hall_prefab"},
    "roles": {"医生": "doctor_avatar"},
    "items": {},
    "npcs": {},
    "buffs": {},
    "effects": {
      "check_resolved:success": "dice_success_fx",
      "check_resolved:failure": "dice_failure_fx",
      "clue_revealed": "clue_glow_fx"
    }
  }
}
```

`scenes` 的键是节点的 `sceneId`，`roles` 的键是剧本角色名，其他键是各自定义的 ID。字段应为已有 ID，缺省资源值回退到对应逻辑 ID。事件效果支持下文 `GameEvent.kind` 及 `check_resolved:success`、`check_resolved:failure`。后端按当前节点、角色及已取得物品提供资源 ID，C 不需要读取完整的剧本秘密。

## 3. C：建团与游戏操作

### 3.1 选角建团

1. 调用 `GET /modules` 或 `GET /modules/{moduleId}` 获取候选角色、人数范围、剧本版本和难度。
2. 按围屏座位顺序选择角色，发送 `selectedRoleIds`。例如固定三人的遗迹模组可以调整座位排列。

```json
{
  "moduleId": "ruins_001",
  "moduleVersion": "1",
  "selectedRoleIds": ["p2", "p1", "p3"],
  "difficulty": "normal",
  "offline": true
}
```

请求地址为 `POST /games`，返回 HTTP 201 和完整 `GameStateResponse`。`selectedRoleIds` 可省略，默认按剧本原始顺序选择最多允许的人数。也可传 `selectedRoles`（角色名称数组），两者不可同时使用。直接导入剧本时可用 `module` JSON 代替 `moduleId`。

每个面板用 `players[].id` 绑定角色，`seatIndex` 从 0 开始，按选角顺序对应围屏座位。模型与规则参与者使用实际选择的角色集合。`gameId` 是当前游戏唯一标识。

### 3.2 运行接口

所有修改接口需要 `expectedRevision`，值来自最新 `GameStateResponse.revision`。涉及角色的请求还需 `playerId`。每个玩家在一项检定中提交其全部骰点一次。

| 接口 | 主要请求字段（另加 `expectedRevision`） |
| --- | --- |
| `GET /games` | 无；存档列表含模组 ID、版本、标题、难度、人数、更新时间及结束状态 |
| `GET /games/{gameId}` | 无；当前完整游戏状态 |
| `POST /games/{gameId}/actions` | `playerId`、`actionId` 或 `text`；选目标时传 `targetId` |
| `POST /games/{gameId}/checks/request` | `playerId`、`actionId`、可选 `targetId`，正式检定申请 |
| `POST /games/{gameId}/presence` | `playerId`、`presence` 为 `away` 或 `present` |
| `POST /games/{gameId}/dice` | `playerId`、`checkId`、`rolls` 数组 |
| `POST /games/{gameId}/checks/cancel` | 发起角色的 `playerId`、当前 `checkId` |
| `POST /games/{gameId}/items` | `playerId`、`itemId`（可用具体物品实例 ID）、可选 `targetId` |
| `POST /games/{gameId}/talk` | `playerId`、`npcId`、`text` |
| `POST /games/{gameId}/round` | `playerId` |
| `POST /games/{gameId}/mode` | `offline` |
| `POST /games/{gameId}/resume` | 无；处理待识别行动或未完成的 AI 叙事 |
| `POST /games/{gameId}/cancel-intent` | 无；取消尚未执行的 AI 行动 |
| `POST /games/{gameId}/save` | `slot`；复制存档，返回新游戏 ID；同 ID 则保存当前游戏 |
| `GET /games/{gameId}/history` | `offset`、`limit`（1–100）、可选 `npcId`、`playerId` |
| `GET /games/{gameId}/events` | `afterSequence`（已有操作编号，缺省0）、`limit`（1–100） |

例如打开石门：

```json
{"expectedRevision": 3, "playerId": "p2", "actionId": "open_gate"}
```

若响应为 `result.status: "awaiting_dice"`，读取 `pendingCheck.id`、`diceSides`、`diceCount`、`waiting`。只允许 `waiting` 中的角色提交。例如 D6 滑掷停稳为 5 时：

```json
{"expectedRevision": 5, "playerId": "p2", "checkId": "上一响应中的真实检定ID", "rolls": [5]}
```

上述 revision 数值仅为示例，实际发送时永远使用最新响应的值。收到最终 `check_resolved` 后，读取 `result.check`、`node.sceneId`、`node.resourceId`，更新剧情场景及动画。多人检定在最后一人提交前保持等待状态，返回 `dice_recorded`。

### 3.3 状态与画面绑定

| 状态字段 | 用途 |
| --- | --- |
| `node` | 当前全队剧情节点及场景资源、说明、结局状态 |
| `players` | 玩家 ID、座位、属性、有效属性、背包、物品实例、Buff、角色资源 |
| `attributeDefinitions`、`itemDefinitions`、`buffDefinitions` | 名称、数值范围、资源、触发方式、次数；物品和 Buff 仅返回当前拥有的类型 |
| `actions[].availability[playerId]` | `enabled`、`reason`、`targetIds`，按钮启用及目标选择 |
| `actions[].requiresDice` | 是否需要检定；实际骰面数量以 `pendingCheck` 为准 |
| `npcs`、`clues` | 当前 NPC、已解锁线索 |
| `roundState` | 回合规则、已参与玩家、待参与玩家及 `canStart` |
| `phase`、`busy`、`activePlayerIds` | 游戏阶段、模型请求处理状态、当前需要操作的玩家 |
| `pendingCheck`、`lastCheck` | 待投骰及最近一次结算结果；旧存档可从检定记录恢复 |
| `lastNarration`、`historyCount` | KP 最新回复、对话数量 |
| `lastResult`、`operationCount` | 最近 HTTP 游戏操作及累计事件编号，读档和丢包后可恢复 |

`phase` 取值为 `ready`、`awaiting_dice`、`waiting_for_ai`、`narrating`、`ended`。空数组 `activePlayerIds` 表示当前没有指定等待的玩家。`busy` 为真时同局正在处理一次修改请求，允许读取状态；避免继续发送会改变游戏的请求。Unity 应使用能够解析 JSON 动态键对象和数组的序列化方式。

状态获取返回 `lastResult`；本次行动或投骰的响应还包含 `result`。`result.status` 比 `result.applied` 更适合 UI 判断，取值包括 `applied`、`blocked`、`awaiting_dice`、`dice_recorded`、`check_resolved`、`waiting_for_ai`。`awaiting_dice` 和 `dice_recorded` 的 `applied` 为 false，表示尚未结算。`check_resolved` 的 `check.success` 决定检定成功或失败。`blocked` 的 `message` 可直接用于界面提示。

### 3.4 状态变化与特效

每个 HTTP 游戏操作获得递增的 `result.sequence` 和 `result.events`。事件类型包括：

- `node_changed`、`scene_changed`、`game_ended`：剧情及视听切换。
- `check_requested`、`dice_submitted`、`check_resolved`、`check_cancelled` 对应检定发起、投骰、结算及取消。收到取消事件后，按事件中的检定 ID 清除对应的待投提示。
- `attribute_changed`、`effective_attribute_changed`：属性与有效属性变化，数值通过 `before`、`after` 表示。
- `inventory_changed`、`item_changed`、`buff_changed`：背包数量、实例次数或 Buff 状态变化。实例 `null` 表示不存在，`unlimited` 表示存在且不限次数。
- `clue_revealed`、`round_started`：线索 UI、回合提示。

每个事件包含 `kind`、`entityId`，必要时包含 `playerId`、`definitionId`、`before`、`after`、`rolls`、`label`、`effectResourceId`。这些变化是一次操作前后权威状态的差值，用于更新显示和播放特效；同一属性的基础值与有效值分别记录，动画可按实际显示的属性选择其一。

收到新的 `result.sequence` 后播放一次对应动画；若响应丢失，用 `GET /games/{id}/events?afterSequence=上次已消费编号` 补齐。事件按操作编号持久保存和分页，重启、读档、复制存档均可恢复。第一次打开存档只需按完整状态渲染，并将本地已消费编号设为 `operationCount`，避免重播历史动画。CLI 继续使用共享规则引擎，HTTP 事件日志仅包含 HTTP 操作；旧 CLI 存档仍能恢复游戏状态与最近骰点结算。

### 3.5 错误、多人并发和 AI 恢复

HTTP 错误具有 `code`、`message`、`detail`，OpenAPI 中定义了响应类型。常见情况：

| HTTP | code | 处理 |
| --- | --- | --- |
| 400 | `unknown_player`、`unknown_target`、`invalid_dice`、`pending_check`、`invalid_request` | 提示玩家并保留当前游戏状态，骰点需与等待角色、检定 ID 和骰面一致 |
| 409 | `stale_revision` | 重新获取状态及未消费事件，确认原操作是否已执行，避免盲目重复结算 |
| 409 | `game_busy` | 等待当前操作完成，再重新读取状态 |
| 409 | `pending_intent`、`pending_request`、`pending_narration` | 恢复或取消待处理请求 |
| 409 | `game_ended`、`module_version_conflict` | 停止当前局修改，或刷新模组详情 |
| 422 | `validation_error` | 修正请求字段格式 |

如果队友中途离席，发起角色可调用取消检定接口。终端版可输入 `/cancel-check`。已提交骰点会作废，剧情与属性维持取消前的状态。再次选择检定行动时，后端会生成新的检定 ID。

同一局由后端串行修改，团队中的状态同步依赖最新 revision。若网络超时导致无法收到响应，先读取 `GET /games/{id}`、`events`，确认是否已提交。若重发原请求，保留原 `expectedRevision`；已提交的版本会被拒绝，待投骰玩家及检定 ID 另外校验。

`offline: true` 支持纯本地联调。AI 联网中断时，系统可使用本地叙事保留结算结果；`pendingIntent` 表示行动尚未执行。切换 `/mode` 的 `offline: false`，然后按返回的 revision 调用 `/resume`，或者 `/cancel-intent` 后选择显式行动。模型可能需要多次请求和复核，C 应有等待/取消提示及适当的客户端超时，并允许读取当前权威状态。

### 3.6 混合骰、正式检定队列与暂离

**骰子按后端指定的槽位生成。** C 优先读取 `pendingCheck.diceSpec`，数组中的每项表示一颗骰子的面数。旧版本回包缺少该字段时，可用 `diceSides` 重复 `diceCount` 次。同面配置保留原字段，使用显式 `diceSpec` 的检定返回 `diceSides: null`，`diceCount` 仍为真实槽数。

例如 `diceSpec: [6, 8, 6]`，骰盘按 D6、D8、D6 绑定槽位，停稳后向 `POST /games/{gameId}/dice` 提交：

```json
{"expectedRevision": 12, "playerId": "p2", "checkId": "check_实际编号", "rolls": [4, 7, 2]}
```

即使三颗骰子停稳顺序不同，`rolls` 仍按槽位排列。D100 在 C 用两颗物理骰构成时，作为一个逻辑槽提交合成后的 1 至 100。后端校验数量、顺序对应的范围和玩家资格，合法提交后再按后端规则判定。B 可在简易行动的 `check` 中使用 `diceSpec: [6, 8]` 加 `difficulty: 9` 表示点数和至少为 9。编译规则可用 `diceAggregate` 或 `die` 选择求和、取最大值或使用指定位置。

**正式检定申请发给 A。** C 用 `actions[].queueAvailability[playerId]` 显示申请按钮与可选目标。提交 `POST /games/{gameId}/checks/request`：

```json
{"expectedRevision": 10, "playerId": "p2", "actionId": "open_gate"}
```

需要选目标时传 `targetId`。申请限当前已配置检定行动，每名玩家至多有一个排队申请。返回的 `result.status: "queued"` 表示已收件，`result.queueEntryId` 为申请编号。一局只运行一项正式检定。后端空闲时会立即尝试激活队首，有检定时则按受理顺序排队。C 从 `checkQueue` 展示顺序，只在 `pendingCheck` 出现时开启正式投掷。`pendingCheck.queueEntryId` 可与申请编号关联，实际投骰使用 `pendingCheck.id`。

前一项结算或取消后，A 重新校验队首的节点、玩家、目标和规则条件，失效项带原因离队。C 从 `check_queued`、`check_queue_removed`、`check_requested` 事件同步显示，使用 `events?afterSequence=...` 补读同一次提交触发的多条操作。响应中 `result` 是本次请求自己的结果，`lastResult` 可能是后续自动激活或失效处理。若读档时 `checkQueue` 非空且没有当前检定，调用 `/resume` 恢复推进。普通自由文本行动继续走 `/actions`。

同一团队检定的动画顺序由 C 管理。`pendingCheck.waiting` 包含全部未交骰者，`activePlayerIds` 排除了暂离者。仅在 A 确认写入骰点后再推进 C 的公共骰盘队列。并发时遇到 `stale_revision`、`game_busy` 或请求超时，先刷新状态和事件，确认本次操作未受理，再按最新状态重试。

**暂离保存座位。** 向 `POST /games/{gameId}/presence` 提交 `{"expectedRevision": 15, "playerId": "p2", "presence": "away"}`，返回用 `present`。C 按 `players[].presence` 与 `presence_changed` 更新面板，保留原 `playerId` 和 `seatIndex`。

- 暂离会移除该玩家尚在等待的正式检定申请，禁止其发起新行动或提交骰点。回合推进的等待名单跳过暂离者。
- 已发起的检定保留参与者和已提交骰点。等待暂离玩家返回，或由发起角色调用 `/checks/cancel` 取消。
- 新的全员检定仍需要所有座位角色在席。要求目标角色投骰的检定也需要该目标在席。
- 暂离是玩家主动选择的状态。网络断线、跨设备身份与设备级公共骰盘调度需按后续部署方案约定。

## 4. 仍需三人共同确认

- 实际模组支持的最小/最大人数、各角色是否必选、是否允许分头探索。当前运行模型为全队共享一个剧情节点。
- 采用 Unity 或网页、同机或跨机部署、围屏座位与布局对应关系。默认使用本机 HTTP。
- C 支持的骰面、物理读点及多骰停稳提交方式。额外骰面可使用虚拟投骰；B 编写规则前应确定范围。
- B 与 C 的场景、角色、物品、NPC、特效资源 ID 清单。A 只传输约定的逻辑标识。
- 多人行动采用全队协商、自由输入及已配置回合规则；C 负责展示、输入冲突及面板绑定，A 校验并结算。

## 5. 联调验收

运行 `python -m pytest tests -q`，新建 `tests/test_integration.py` 验证 B 的模组验证、预编译、发布与版本更新，以及 C 的选角、多人骰点、条件按钮、结构化事件、错误格式和重启读档。所有联调测试使用临时存档和模组目录。
