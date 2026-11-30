# 设备序列号迁移与归并 API

同一台设备因序列号大小写不同（如 `A1B2C3` / `a1b2c3`）被登记成多条设备记录、
检修记录分散在不同设备 ID 下。本服务基于 **FastAPI + PostgreSQL** 提供：

- 序列号仅允许英文字母和数字，**查重忽略大小写**（归一化为大写）；
- 已有号拒绝新登记；同一新号并发登记最多成功一笔；
- 运维查询重号组，选择保留的设备 ID 归并：同组检修全部归入保留 ID，其余设备移除；
- 归并失败整组回滚、保持原状；
- 与归并并发的检修若成功提交，之后一定能从保留 ID 查到；
- 向已移除 ID 登记检修明确报错，其他设备登记/检修不受影响；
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

### 5. 数据库级唯一约束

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

pytest -q                               # 14 个用例，需可连接 PostgreSQL
bash scripts/e2e.sh                     # 端到端流程（需 jq）
python scripts/stress_concurrency.py    # 并发交错压测
```

测试覆盖：序列号校验、忽略大小写冲突、12 线程并发登记仅 1 笔成功、
归并迁移与回滚、已移除设备 410、归并/检修并发两种时序、
唯一索引启用/拦截/失败重试与幂等。

## 六、目录结构

```
app/
  config.py        环境变量与常量
  database.py      SQLAlchemy 引擎/会话
  models.py        Device / Maintenance ORM
  serials.py       序列号校验、归一化、咨询锁
  schemas.py       Pydantic 模型
  exceptions.py    业务异常与 HTTP 状态码映射
  services.py      登记、检修、查重、归并、唯一约束
  routers.py       HTTP 路由
  main.py          FastAPI 入口与异常处理
  seed.py          幂等建表与重号样例
tests/             pytest 用例
scripts/           e2e.sh 端到端脚本、stress_concurrency.py 并发压测
Dockerfile / docker-compose.yml / requirements.txt
```
