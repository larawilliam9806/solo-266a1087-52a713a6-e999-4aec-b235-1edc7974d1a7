"""基础规则：序列号校验、忽略大小写查重、并发登记只有一笔成功。"""
import threading

from app.serials import normalize_serial, validate_serial

import pytest


def test_serial_validation_rules():
    assert validate_serial("abc123") == "abc123"
    assert normalize_serial("AbC") == "ABC"
    for bad in ["", "ab-12", "sn 001", "设备01", "a/b", "a.b"]:
        with pytest.raises(ValueError):
            validate_serial(bad)


def test_register_and_duplicate_conflict_case_insensitive(client):
    r1 = client.post("/api/v1/devices", json={"serial": "Abc123"})
    assert r1.status_code == 201, r1.text
    device_id = r1.json()["id"]

    # 同号不同大小写 -> 拒绝
    r2 = client.post("/api/v1/devices", json={"serial": "ABC123"})
    assert r2.status_code == 409
    assert r2.json()["code"] == "serial_conflict"
    assert r2.json()["existing_device_id"] == device_id

    # 非法字符 -> 422
    r3 = client.post("/api/v1/devices", json={"serial": "SN-001"})
    assert r3.status_code == 422


def test_concurrent_registration_only_one_succeeds(client):
    results: list[int] = []
    barrier = threading.Barrier(12)

    def worker():
        barrier.wait()
        resp = client.post("/api/v1/devices", json={"serial": "Race001"})
        results.append(resp.status_code)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results).count(201) == 1
    assert sorted(results).count(409) == 11

    devices = client.get("/api/v1/devices").json()
    assert [d["serial"] for d in devices] == ["Race001"]
