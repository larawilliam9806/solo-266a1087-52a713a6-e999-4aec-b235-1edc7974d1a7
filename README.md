# 设备序列号迁移与归并 API

同一台设备因序列号大小写不同（如 `A1B2C3` / `a1b2c3`）被登记成多条设备记录、
检修记录分散在不同设备 ID 下。本服务基于 **FastAPI + PostgreSQL** 提供：

- 序列号仅允许英文字母和数字，**查重忽略大小写**（归一化为大写）；
- 已有号拒绝新登记；同一新号并发登记最多成功一笔；
- 运维查询重号组，选择保留的设备 ID 归并：同组检修全部归入保留 ID，其余设备移除；
- 归并失败整组回滚、保持原状；
- 与归并并发的检修若成功提交，之后一定能从保留 ID 查到；
- 向已移除 ID 登记检修明确报错，其他设备登记/检修不受影响；
- **误归并纠错**：运维提交被移除设备 ID 与核实后的新序列号，沿用原 ID 恢复设备，
  仅迁回该设备当时移出的检修（保留检修 ID），归并后给保留设备补录的检修不受影响；
- 缺少归属记录的旧归并明确拒绝纠错；同设备并发纠错、纠错与新登记争用同号，
  只允许一笔成功，另一笔报冲突；设备恢复与检修迁回同事务生效，失败保持原归并结果；
- 重号清零后可启用数据库级唯一约束（部分唯一索引），启用期间登记不中断，
  启用失败可重试，重号始终被拦截。

## 一、docker compose 启动

```bash
docker compose up --build
```

- PostgreSQL 16：`localhost:5432`，库名/用户/口令均为 `app/app`（见 `docker-compose.yml`）；
- API：`http://localhost:8000`，交互式文档 `http://localhost:8000/docs`；
- 容器启动时自动执行 `app/seed.py`：建表并幂等写入重号样例数据。

样例数据（`app/seed.py`）：

| 序列号变体 | 含义 |
| --- | --- |
| `A1B2C3` / `a1b2c3` / `A1b2c3` | 同一台设备被登记 3 次，共 4 条检修 |
| `Pump007` / `pump007` | 同一台设备被登记 2 次，共 2 条检修 |
| `Z9Z9Z9` | 无重号对照设备 |

停止并清空数据卷：

```bash
docker compose down -v
```

## 二、API 一览（前缀 `/api/v1`）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/devices` | 登记设备，body `{"serial": "Abc123"}` |
| GET | `/devices?include_removed=false` | 设备列表（默认不含已移除） |
| GET | `/devices/{id}` | 设备详情，含全部检修记录 |
| POST | `/devices/{id}/maintenances` | 登记检修，body `{"description": "..."}` |
| GET | `/duplicates` | 列出所有重号组（忽略大小写） |
| POST | `/merge` | 归并重号组，body `{"serial":"a1b2c3","keep_device_id":"..."}` |
| POST | `/corrections` | 纠正误归并，body `{"removed_device_id":"...","new_serial":"Verified01"}` |
| GET | `/unique-constraint` | 查询数据库唯一索引状态 |
| POST | `/unique-constraint/enable` | 重号清零后启用数据库级唯一约束 |
| GET | `/health` | 健康检查 |

错误响应统一为 `{"code": "...", "message": "..."}`，常见状态码：

| HTTP | code | 场景 |
| --- | --- | --- |
| 422 | `invalid_serial` / FastAPI 校验 | 序列号含非字母数字字符或为空 |
| 409 | `serial_conflict` | 序列号已存在（忽略大小写），响应带 `existing_device_id` |
| 404 | `device_not_found` / `no_duplicates` | 设备不存在 / 不是有效重号组或保留 ID 不在组内 |
| 410 | `device_removed` | 向已归并移除的设备登记检修，响应带 `merged_into_id` |
| 409 | `correction_conflict` | 纠错设备在役，或核实序列号与在役设备撞号（忽略大小写） |
| 409 | `merge_not_tracked` | 设备来自缺少归属记录的旧归并，拒绝纠错 |
| 409 | `duplicates_remaining` | 仍有重号，无法启用唯一约束 |
| 409 | `unique_index_build_failed` | 建索引失败（可重试） |

## 三、典型运维流程

```bash
# 1. 查看重号组
curl -s http://localhost:8000/api/v1/duplicates | jq

# 2. 选择保留 ID 归并（同组检修自动迁移，其余设备标记 removed）
curl -s -X POST http://localhost:8000/api/v1/merge \
  -H 'Content-Type: application/json' \
  -d '{"serial":"a1b2c3","keep_device_id":"<保留设备UUID>"}'

# 2.1 若发现某台设备被误归并：提交其设备 ID 与核实后的新序列号纠错，
#     设备沿用原 ID 恢复，仅迁回它当时移出的检修（检修 ID 不变）
curl -s -X POST http://localhost:8000/api/v1/corrections \
  -H 'Content-Type: application/json' \
  -d '{"removed_device_id":"<被移除设备UUID>","new_serial":"Verified01"}'

# 3. 所有重号组清理完后，启用数据库级唯一约束
curl -s -X POST http://localhost:8000/api/v1/unique-constraint/enable
```

## 四、关键设计与并发正确性

### 1. 序列号规则与忽略大小写查重

- `app/serials.py` 用正则 `^[A-Za-z0-9]+$` 校验；
- 归一化字段 `devices.serial_norm = upper(serial)`，所有查重、归并均按该字段进行；
- 原始大小写保留在 `devices.serial`。

### 2. 并发登记：咨询锁 + 表级部分唯一索引双保险

登记同一序列号时先取 **PostgreSQL 事务级咨询锁**
（`pg_advisory_xact_lock`，键为归一化序列号的哈希），在锁内做
“查重 → 插入 → 提交”，因此同号并发登记被串行化，最多一笔成功，其余拿到
`409 serial_conflict`。不同序列号使用不同锁键，互不阻塞。

### 3. 归并的原子性

归并在**单事务 + 同序列号咨询锁**内完成：

1. 锁内读取同组全部在役设备，校验保留 ID 属于该组且组内至少 2 条；
2. 一条 `UPDATE` 把其余设备的检修记录 `device_id` 全部改挂到保留 ID；
3. 其余设备置 `status='removed'`、`merged_into_id=保留ID`；
4. 提交。任一步失败立即回滚，整组保持原状（测试 `test_merge_rolls_back_when_failed`）。

### 4. 归并与检修并发

检修登记取**同一把序列号咨询锁**，并在加锁后重新读取设备状态：

- 检修先拿锁并提交 → 归并随后拿锁，该检修随同组记录一起迁到保留 ID，
  之后可从保留 ID 查到；
- 归并先拿锁并提交 → 检修排队拿到锁后发现设备已 `removed`，返回
  `410 device_removed`，不会产生孤儿检修。

该交错由 `scripts/stress_concurrency.py` 各 50 轮确定性验证，另含 50 轮真实线程并发。

### 5. 误归并纠错：归属记录 + 设备/序列号双锁

归并时除迁移检修外，额外写入两类审计数据：

- `merge_events`：一次归并一条，记录归一化序列号与保留设备 ID；
- `maintenance_transfers`：**每条迁出检修一行**，记录检修 ID、迁出前的原设备 ID
  （`source_device_id`）、迁入的保留设备 ID 与所属归并事件。被移除设备的
  `devices.merge_event_id` 指向对应事件。

纠错 `POST /corrections` 在**单事务**内完成，任一步失败整体回滚、保持原归并结果：

1. 先取**设备级咨询锁**（串行化对同一设备的并发纠错），再取**序列号级咨询锁**
   （与新登记争用同一序列号互斥）；固定“先设备后序列号”的加锁顺序避免死锁；
2. 校验设备存在、当前为 `removed`，且 `merge_event_id` 非空——
   旧归并没有归属记录（字段为空）直接返回 `409 merge_not_tracked`；
3. 忽略大小写校验核实后的新序列号未被在役设备占用，冲突返回
   `409 correction_conflict`（带 `existing_device_id`）；
4. 仅按归属记录迁回**该设备当时移出**的检修，`device_id` 改回原设备、
   **检修 ID 与创建时间不变**；归并后给保留设备补录的检修不在归属记录中，原样保留；
5. 设备沿用**原 ID** 恢复为 `active`，写入新序列号并清空归并指针后提交。

并发正确性由双咨询锁保证，库级部分唯一索引始终作为最后兜底：

- 同一设备并发纠错 → 设备锁串行化，第一笔恢复成功，第二笔发现设备已在役，报
  `409 correction_conflict`；
- 纠错与新登记争用同一序列号（忽略大小写）→ 序列号锁串行化，只允许一笔占用该号，
  另一笔报 `409`，库内在役设备序列号恒唯一。

该不变量由 `scripts/stress_correction.py` 各 50 轮真实线程并发验证。

### 6. 唯一索引启用的连接状态复位

`CREATE INDEX CONCURRENTLY` 需在 autocommit 连接上执行。该连接从引擎池借出后会把
psycopg 原生 `autocommit` 置为 `True`，**归还前必须复位为原值**，并 `RESET`
会话级 `lock_timeout` / `statement_timeout`：否则复用该连接的普通请求会一直运行在
autocommit 模式，事务级咨询锁在每条语句后立即释放，并发登记将失去串行化保证。
回归测试 `test_enable_does_not_leak_autocommit_into_pool` 固化该约束。

### 7. 数据库级唯一约束

重号清零后通过

```sql
CREATE UNIQUE INDEX CONCURRENTLY ux_devices_serial_norm_active
ON devices (serial_norm) WHERE status = 'active';
```

启用部分唯一索引（已移除设备不占唯一值）：

- `CONCURRENTLY` 不阻塞启用期间的正常登记；
- 启用前先查重，仍有重号直接 `409 duplicates_remaining`，不会留下无效索引；
- 建索引失败会遗留 `invalid` 索引，接口每次先 `DROP INDEX IF EXISTS` 再重建，
  因此**失败后可反复重试**；连接设置了 `lock_timeout=5s`、`statement_timeout=60s`
  避免被长事务无限挂起；
- 启用后应用层咨询锁查重仍然生效，数据库索引作为最后兜底，重号不可能落库。

## 五、本地开发与测试

```bash
pip install -r requirements.txt
export DATABASE_URL='postgresql+psycopg://app@localhost:5432/snm'
python -m app.seed                      # 建表 + 样例数据（幂等）
uvicorn app.main:app --reload

pytest -q                               # 28 个用例，需可连接 PostgreSQL
bash scripts/e2e.sh                     # 端到端流程（需 jq）
bash scripts/e2e_correction.sh          # 误归并纠错端到端流程（需 jq）
python scripts/stress_concurrency.py    # 归并/检修并发交错压测
python scripts/stress_correction.py     # 纠错并发压测
```

测试覆盖：序列号校验、忽略大小写冲突、12 线程并发登记仅 1 笔成功、
归并迁移与回滚、已移除设备 410、归并/检修并发两种时序、
唯一索引启用/拦截/失败重试与幂等、连接 autocommit 复位回归；
以及纠错的归属记录、原 ID 恢复、仅迁回本设备检修且检修 ID 不变、
旧归并拒绝、撞号 409、失败整体回滚、同设备并发纠错与纠错/登记争用只成一笔、
唯一索引启用后纠错仍正确。

## 六、目录结构

```
app/
  config.py        环境变量与常量
  database.py      SQLAlchemy 引擎/会话
  models.py        Device / Maintenance / MergeEvent / MaintenanceTransfer ORM
  serials.py       序列号校验、归一化、序列号/设备咨询锁
  schemas.py       Pydantic 模型
  exceptions.py    业务异常与 HTTP 状态码映射
  services.py      登记、检修、查重、归并、纠错、唯一约束
  routers.py       HTTP 路由
  main.py          FastAPI 入口与异常处理
  seed.py          幂等建表与重号样例
tests/             pytest 用例（含 test_correction.py 纠错专项）
scripts/           e2e 脚本、stress_concurrency / stress_correction 并发压测
Dockerfile / docker-compose.yml / requirements.txt
```
