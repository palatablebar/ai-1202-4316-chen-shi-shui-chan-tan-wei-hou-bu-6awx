> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 晨市水产摊位候补

农贸市集场务员处理晨市水产短租候补登记，服务给出同时满足摊方设备和经营时间的候补邀约。适用记录、词典及运营事件存放在本地 SQLite 文件中。查询响应包含对象修订号与处置原因。

## 运行与核对

```bash
PYTHONPATH=src python3 -m fishstalls demo
python3 -m unittest
```

`demo` 使用临时台账，输出 `normal`、`degraded`、`updated` 与 `restored` 四个阶段。`initial_import.quarantine` 给出异常行号。`versions` 对应本次使用的词典、索引和业务裁决版号。`business_result` 是农贸市集场务员需要读取的结果。

## 常用命令

```bash
PYTHONPATH=src python3 -m fishstalls bootstrap
PYTHONPATH=src python3 -m fishstalls status
```

`bootstrap` 把随附数据写入空台账。`match-stall --input 文件` 读取一条 JSON 查询，`import`、`publish`、`rollback`、`signal` 接受同样的输入方式。`--input -` 从标准输入读取。请求结构见 [接口与数据说明](docs/SPEC.md)。

## 批量候补出邀约

一批水产商贩的跨单排位（高用电优先与登记先后的权衡、同摊清场间隔、最短租时、改派/留空、批前已占与封档排除、回退旧版后全批同版、错单单独退回）走现有批量接口的分配模式：

```bash
python3 scripts/run_batch_scenario.py
# 产物：outputs/batch-invitation-plan.json（可对账计划）
#       outputs/batch-invitation-plan.md（场务员邀约单）
```

也可对已 `bootstrap` 的台账直接调用：

```bash
PYTHONPATH=src python3 -m fishstalls batch-invite --input 批次.json --role operator
curl -fsS http://127.0.0.1:18215/api/match-stall/batch-invite -H 'Content-Type: application/json' --data @批次.json
```

批次请求与排位规则见 [SPEC.md「批量候补邀约排位」](docs/SPEC.md)，边界回归见 `tests/test_batch_invite.py`。

## 启动服务

```bash
docker compose up -d --build
docker compose exec -T app python3 -m fishstalls bootstrap
curl -fsS http://127.0.0.1:18215/healthz
curl -fsS http://127.0.0.1:18215/routes
```

本机可执行 `PYTHONPATH=src python3 -m fishstalls serve`。HTTP 维护端点使用环境变量 `SERVICE_OPERATOR_TOKEN`，其他已配置身份使用各自的令牌。示例查询存于 `sample_data/stall-openings.json` 的 `normal` 字段。测试可用 Python 3.11 自带的 `unittest`，已有 pytest 的环境也可直接执行 `pytest -q`。
