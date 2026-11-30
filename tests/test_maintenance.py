"""检修登记规则：已移除设备报错，其他设备不受影响。"""
import uuid


def test_maintenance_on_active_device(client):
    device = client.post("/api/v1/devices", json={"serial": "Mnt001"}).json()
    r = client.post(
        f"/api/v1/devices/{device['id']}/maintenances",
        json={"description": "例行检修"},
    )
    assert r.status_code == 201, r.text
    assert r.json()["device_id"] == device["id"]

    detail = client.get(f"/api/v1/devices/{device['id']}").json()
    assert len(detail["maintenances"]) == 1


def test_maintenance_on_removed_device_rejected_others_unaffected(client, db):
    from tests.conftest import make_device

    removed = make_device(db, "Removed01", status="removed")
    other = make_device(db, "Other01")
    db.commit()

    # 向已移除 ID 登记检修 -> 410
    r = client.post(
        f"/api/v1/devices/{removed.id}/maintenances",
        json={"description": "不应成功"},
    )
    assert r.status_code == 410
    assert r.json()["code"] == "device_removed"

    # 其他设备照常登记
    r2 = client.post(
        f"/api/v1/devices/{other.id}/maintenances",
        json={"description": "正常检修"},
    )
    assert r2.status_code == 201

    # 不存在的设备 -> 404
    r3 = client.post(
        f"/api/v1/devices/{uuid.uuid4()}/maintenances",
        json={"description": "x"},
    )
    assert r3.status_code == 404


def test_removed_device_not_in_default_list(client, db):
    from tests.conftest import make_device

    make_device(db, "Alive01")
    make_device(db, "Gone01", status="removed")
    db.commit()

    active = client.get("/api/v1/devices").json()
    assert {d["serial"] for d in active} == {"Alive01"}

    all_devices = client.get("/api/v1/devices", params={"include_removed": True}).json()
    assert {d["serial"] for d in all_devices} == {"Alive01", "Gone01"}
