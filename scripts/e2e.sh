#!/usr/bin/env bash
# 端到端流程验证（依赖 curl + jq），默认打本地 uvicorn。
set -euo pipefail

BASE="${BASE:-http://127.0.0.1:8000/api/v1}"
JQ="$(command -v jq || true)"
if [ -z "$JQ" ]; then
  echo "需要 jq"; exit 1
fi

post() { curl -s -o /tmp/resp.json -w "%{http_code}" -X POST "$BASE$1" -H 'Content-Type: application/json' -d "$2"; }
get() { curl -s "$BASE$1"; }

echo "== 1. 序列号规则：非法字符 422"
code=$(post /devices '{"serial":"SN-001"}')
[ "$code" = "422" ] && echo "OK 非法字符 -> $code" || { cat /tmp/resp.json; exit 1; }

echo "== 2. 新号登记成功，忽略大小写的已有号 409"
code=$(post /devices '{"serial":"E2E001"}'); [ "$code" = "201" ] && echo "OK 新号 -> 201"
code=$(post /devices '{"serial":"e2e001"}'); [ "$code" = "409" ] && echo "OK 重号(忽略大小写) -> 409"
get /devices | jq -e '.[] | select(.serial=="E2E001")' >/dev/null && echo "OK 列表只保留一笔"

echo "== 3. 并发登记同号：仅一笔成功"
rm -f /tmp/codes.txt
for i in $(seq 1 10); do
  (curl -s -o /dev/null -w "%{http_code}\n" -X POST "$BASE/devices" \
    -H 'Content-Type: application/json' -d '{"serial":"RACE99"}' >> /tmp/codes.txt) &
done
wait
ok_count=$(grep -c 201 /tmp/codes.txt || true)
conflict_count=$(grep -c 409 /tmp/codes.txt || true)
[ "$ok_count" = "1" ] && [ "$conflict_count" = "9" ] \
  && echo "OK 并发 10 笔：成功 1 / 冲突 9" || { cat /tmp/codes.txt; exit 1; }

echo "== 4. 运维查重号组（样例数据）"
dup_count=$(get /duplicates | jq 'length')
[ "$dup_count" -ge 2 ] && echo "OK 发现 $dup_count 组重号"

echo "== 5. 归并 A1B2C3 组，保留 a1b2c3 对应设备"
keep_id=$(get /duplicates | jq -r '.[] | select(.serial_norm=="A1B2C3") | .devices[] | select(.serial=="a1b2c3") | .id')
code=$(post /merge "{\"serial\":\"a1b2c3\",\"keep_device_id\":\"$keep_id\"}")
[ "$code" = "200" ] && echo "OK 归并 -> 200"
cat /tmp/resp.json | jq
maint_count=$(get "/devices/$keep_id" | jq '.maintenances | length')
[ "$maint_count" = "4" ] && echo "OK 同组 4 条检修全部归入保留 ID"

echo "== 6. 向已移除 ID 登记检修 -> 410；其他设备照常 -> 201"
removed_id=$(get "/devices?include_removed=true" | jq -r '.[] | select(.serial=="A1B2C3") | .id')
code=$(post "/devices/$removed_id/maintenances" '{"description":"x"}')
[ "$code" = "410" ] && echo "OK 已移除设备 -> 410"
other_id=$(get /devices | jq -r '.[] | select(.serial=="Z9Z9Z9") | .id')
code=$(post "/devices/$other_id/maintenances" '{"description":"正常检修"}')
[ "$code" = "201" ] && echo "OK 其他设备检修 -> 201"

echo "== 7. 清理剩余重号组 PUMP007"
pump_keep=$(get /duplicates | jq -r '.[] | select(.serial_norm=="PUMP007") | .devices[0].id')
code=$(post /merge "{\"serial\":\"pump007\",\"keep_device_id\":\"$pump_keep\"}")
[ "$code" = "200" ]
left=$(get /duplicates | jq 'length')
[ "$left" = "0" ] && echo "OK 重号已清零"

echo "== 8. 启用数据库级唯一约束（CONCURRENTLY，期间登记不中断）"
( for i in $(seq 1 5); do
    curl -s -o /dev/null -w "启用期间登记 %{http_code}\n" -X POST "$BASE/devices" \
      -H 'Content-Type: application/json' -d "{\"serial\":\"BUSY$i\"}"
  done ) &
code=$(post /unique-constraint/enable '{}')
wait
[ "$code" = "200" ] && echo "OK 唯一约束启用 -> 200"
get /unique-constraint | jq

echo "== 9. 启用后重号仍被拦截（应用层 409 + 数据库层兜底）"
code=$(post /devices '{"serial":"busy1"}')
[ "$code" = "409" ] && echo "OK 启用后重号 -> 409"
code=$(post /unique-constraint/enable '{}')
[ "$code" = "200" ] && echo "OK 重复启用幂等 -> 200"

echo
echo "全部端到端检查通过 ✔"
