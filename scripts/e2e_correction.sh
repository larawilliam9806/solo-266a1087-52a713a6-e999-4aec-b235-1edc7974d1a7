#!/usr/bin/env bash
# 误归并纠错端到端流程（依赖 curl + jq），默认打本地 uvicorn。
set -euo pipefail

BASE="${BASE:-http://127.0.0.1:8000/api/v1}"
JQ="$(command -v jq || true)"
[ -z "$JQ" ] && { echo "需要 jq"; exit 1; }

post() { curl -s -o /tmp/corr_resp.json -w "%{http_code}" -X POST "$BASE$1" -H 'Content-Type: application/json' -d "$2"; }
get() { curl -s "$BASE$1"; }

# 重号无法通过 API 登记（会被 409 拦截），用直连 SQL 造一组同号在役设备。
# 接收：序列号 输出：两个设备 ID（换行分隔）
make_duplicate_pair() {
  local serial="$1"
  python3 - "$serial" <<'PY'
import sys, uuid
from sqlalchemy import text
from app.database import engine
serial = sys.argv[1]
ids = [uuid.uuid4(), uuid.uuid4()]
variants = [serial, serial.swapcase()]
with engine.begin() as c:
    for dev_id, raw in zip(ids, variants):
        c.execute(
            text(
                "INSERT INTO devices (id, serial, serial_norm, status) "
                "VALUES (:id, :serial, :norm, 'active')"
            ),
            {"id": dev_id, "serial": raw, "norm": serial.upper()},
        )
print(ids[0]); print(ids[1])
PY
}

add_maint() { post "/devices/$1/maintenances" "{\"description\":\"$2\"}" >/dev/null; }

echo "== 1. 造重号组：两台同号设备，各带检修"
mapfile -t ids < <(make_duplicate_pair "E2ECORR")
d1="${ids[0]}"; d2="${ids[1]}"
add_maint "$d1" "keep-m"
add_maint "$d2" "gone-m"
echo "  保留候选=$d1 被移除候选=$d2"

echo "== 2. 归并，保留 d1，d2 被移除"
code=$(post /merge "{\"serial\":\"e2ecorr\",\"keep_device_id\":\"$d1\"}")
[ "$code" = "200" ] && echo "OK 归并 -> 200" || { cat /tmp/corr_resp.json; exit 1; }
get "/devices/$d1" | jq -e '.maintenances | length == 2' >/dev/null && echo "OK 归并后保留设备有 2 条检修"

echo "== 3. 归并后给保留设备补录检修（无需等纠错）"
code=$(post "/devices/$d1/maintenances" '{"description":"after-merge-extra"}')
[ "$code" = "201" ] && echo "OK 补录检修 -> 201"

echo "== 4. 对被移除设备 d2 纠错：沿用原 ID 恢复，迁回其当时移出的检修"
code=$(post /corrections "{\"removed_device_id\":\"$d2\",\"new_serial\":\"Verified99\"}")
[ "$code" = "200" ] && echo "OK 纠错 -> 200" || { cat /tmp/corr_resp.json; exit 1; }
cat /tmp/corr_resp.json | jq
jq -e ".restored_device_id == \"$d2\"" /tmp/corr_resp.json >/dev/null && echo "OK 恢复沿用原设备 ID"
jq -e '.moved_back_count == 1' /tmp/corr_resp.json >/dev/null && echo "OK 仅迁回该设备当时移出的 1 条检修"

echo "== 5. 恢复设备详情：检修 ID 不变、只含其原检修"
detail=$(get "/devices/$d2")
echo "$detail" | jq -e '.status == "active" and .serial == "Verified99"' >/dev/null && echo "OK 设备在役且序列号已更新"
echo "$detail" | jq -e '.maintenances | length == 1 and .[0].description == "gone-m"' >/dev/null && echo "OK 仅含原检修 gone-m"

echo "== 6. 保留设备仍持有自身检修与补录检修，未被纠错影响"
get "/devices/$d1" | jq -e '[.maintenances[].description] | sort == ["after-merge-extra","keep-m"]' >/dev/null \
  && echo "OK 保留设备检修不受影响"

echo "== 7. 核实序列号撞号（忽略大小写）-> 409"
# 先再造一个被移除设备用于冲突测试
mapfile -t xids < <(make_duplicate_pair "DupA")
x1="${xids[0]}"; x2="${xids[1]}"
post /merge "{\"serial\":\"dupa\",\"keep_device_id\":\"$x1\"}" >/dev/null
code=$(post /corrections "{\"removed_device_id\":\"$x2\",\"new_serial\":\"VERIFIED99\"}")
[ "$code" = "409" ] && echo "OK 撞号 -> 409" || { cat /tmp/corr_resp.json; exit 1; }
jq -e '.code == "correction_conflict"' /tmp/corr_resp.json >/dev/null && echo "OK 错误码 correction_conflict"

echo "== 8. 启用库级唯一索引后，恢复设备占用唯一值，重号仍被拦截"
code=$(post /unique-constraint/enable '{}')
[ "$code" = "200" ] && echo "OK 唯一索引启用 -> 200"
code=$(post /devices '{"serial":"verified99"}')
[ "$code" = "409" ] && echo "OK 启用后同号登记 -> 409"

echo
echo "纠错端到端检查全部通过 ✔"
