# 晨市水产摊位候补接口与数据说明

农贸市集场务员查询晨市水产短租候补登记时，使用 `POST /api/match-stall`。可以在调用之前查看 `GET /healthz` 和 `GET /routes`。

## 查询契约

```json
{
  "at": 1796176800,
  "request": "replay-normal",
  "query": "找 有冲水的档",
  "facts": {
    "kind": "fish",
    "needs_water": true,
    "power_w": 800,
    "budget": 50.0,
    "start": 1796177100,
    "end": 1796191200,
    "market_buffer": 10
  },
  "limit": 6
}
```

`request` 是同一身份下的幂等键。`at` 使用 UTC Unix 秒，省略时取当前时间。`limit` 范围为 1 至 20。已验证身份可通过 `follows` 指向自己的上一条请求，查询词「还有呢」会沿用原问题，并读取当前词典、目录与授权。相同请求键不能用于不同的输入。批量查询发送到 `POST /api/match-stall/batch`，请求体为 `{"queries":[...]}`，最多 24 条，整批使用同一个发布版号。

### 批量候补邀约排位

场务员给一批商贩出邀约时，在批量请求上带 `"allocate": true`（或在每条订单上给登记元数据），即走跨单排位：

```json
{
  "batch": "water-vendors-early-20261202",
  "at": 1796175000,
  "allocate": true,
  "persist_reservations": false,
  "queries": [
    {"request": "v-1", "query": "找 有冲水的档", "at": 1796175000,
     "facts": {"kind": "fish", "needs_water": true, "power_w": 1500, "budget": 50.0,
                "start": 1796177100, "end": 1796191200, "market_buffer": 10},
     "limit": 10, "registered_at": 1796169720, "seq": 1,
     "vendor": {"name": "海盛大宗水产", "tier": "large"}}
  ]
}
```

每条订单可带 `registered_at`（登记时刻）、`seq`（登记序号）、`vendor.name/tier` 或顶层 `tier/scale`、显式 `priority`；缺省时以批次时刻与列表序号兜底。另有 `POST /api/match-stall/batch-invite`，请求体改用 `{"orders":[...]}`（也接受 `queries`），返回 `items`（每单 `ok` 与回执/错误信封）加 `allocation` 计划。CLI 对应 `PYTHONPATH=src python3 -m fishstalls batch-invite --input 批次.json --role operator`。

排位规则（实现见 `src/fishstalls/batch_invite/`，测试见 `tests/test_batch_invite.py`）：

* 整批在一个事务开头读取同一发布版号，所有订单的词典改写、似然比召回与裁决都绑定该版；切版回退到旧版时全批仍按同一版召回和排位。
* 选项偏好按该版融合排位 `(LR 融合名次, 业务裁决次序, 摊键)` 取序。主张顺序先照顾高用电户（`facts.power_w` 大者先，显式 `priority` 可覆盖），同权重按 `registered_at, seq, request` 恢复登记先后。
* 同一摊的相邻邀约之间保留 `60 * max(clean_buffer, facts.market_buffer)` 秒清场余量；每单时段长度不少于摊位 `min_hours*3600`；窗口左闭右开。排不下时沿召回排位改派下一可行摊（`INVITED_REASSIGNED`），全部不可行则显式留空 `BATCH_CAPACITY_EXHAUSTED` 或 `NO_ELIGIBLE_STALL`，不重复占摊、不压缩余量。
* 批前预约（按批次时刻折叠的 `reservation` 事件）作为共享台账种子；封档/撤回墓碑、`block` 停用与无权限记录不进入邀约。计划的 `scope` 列出 `sealed_or_withdrawn`、`blocked` 与 `pre_batch_occupied_stalls`，`stall_schedule` 给出每摊批前与本批时段。
* 单条订单的校验/裁决错误用 SAVEPOINT 隔离，以错误信封在 `decisions`/`items` 与 `errors` 中单独退回（含 `error`、`field`、`status`），其余订单照常出邀约并落回执。不带 `allocate` 且无登记元数据的 `/batch` 保持原有逐单独立、整批原子的语义。
* 计划同时返回 `fifo_baseline`：纯登记先后贪心的对照结果，用于核对“早登记小户占住大户唯一可用摊”的反例是否被优先裁决与改派纠正。`persist_reservations=true` 时把排出的邀约写成 `reservation` 事件，复用 M6 的修订与容量校验，事件键幂等。

随附完整工单演练：`python3 scripts/run_batch_scenario.py`（夹具 `sample_data/batch-invitations.json`，产物 `outputs/batch-invitation-plan.json` 与 `outputs/batch-invitation-plan.md`）。

| 请求字段 | JSON 类型 | 示例 |
|---|---|---|
| `kind` | 字符串 | `"fish"` |
| `needs_water` | 布尔 | `true` |
| `power_w` | 整数 | `800` |
| `budget` | 数值 | `50.0` |
| `start` | 整数 | `1796177100` |
| `end` | 整数 | `1796191200` |
| `market_buffer` | 整数 | `10` |

查询也接受 ` 经营类=值`，可直接提供 `kind`。同一字段在两处给值时必须一致。

## 写入和发布

| 路由 | 关键字段 | 处理 |
|---|---|---|
| `POST /api/import` | `batch`, `rows` | 暂存待发布记录，返回通过数与隔离行。 |
| `POST /api/publish` | `expected`, `batch` 或 `aliases` | 对发布头做版本比较，生成新快照。 |
| `POST /api/rollback` | `expected`, `target` | 保留持续撤回标记与缩小后的授权范围。 |
| `POST /api/signals` | `event`, `target`, `kind`, `revision`, `at`, `data` | 按目标修订号写入实时事件，重试使用原事件键。 |
| `GET /api/state` | 操作员身份 | 查看版本历史和近期响应汇总。 |

发布响应的 `impact` 下用 `available_by_vendor_type` 展示本版业务目录。运行状态的 `traffic.seller_invites` 汇总近期查询中实际出具的结果和拒绝原因。

来源行具有 `key`、`revision`、`label`、`body`、`market`、`group`、`opens`、`closes`、`audience`、`tags` 和领域专用的 `fields`。词典条目包括 `term`、`target`、`locale`、`from`、`until` 与 `priority`。增量撤单只提交 `key`、`revision` 和 `withdraw: true`。时间窗口采用左闭右开。

## 检索与响应

本服务使用 `带 Dirichlet 平滑的词项似然比` 文本检索和 `exact` 辅助路径。每路先确定名次，再加总 `1 / (28 + rank)`。无权限和已停用记录不进入倒排集合。授权变动以当前时间和请求时间中较晚的时间核验，特征观测仍读取请求时点。每个返回结果附业务判定理由、来源和对象修订号。`metrics.considered` 等于 `eligible + withheld`，`rendered` 受结果数量上限约束。

`status=insufficient_evidence` 表示没有可返回的业务结果。常见请求错误包括 `OBJECT_REQUIRED`、`REQUEST_ID_CONFLICT`、`EDITION_ADVANCED`。写请求和读取发布状态要求配置的操作员令牌，匿名查询只能使用读者权限，不能承接其他查询的会话上下文。
