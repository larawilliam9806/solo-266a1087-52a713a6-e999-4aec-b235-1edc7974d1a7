"""重号查询、归并、失败回滚、归并与检修并发。"""
import threading
import uuid

import pytest
from sqlalchemy import select

from app.exceptions import DeviceRemovedError
from app.models import Device, Maintenance
from app.serials import normalize_serial


def test_find_duplicate_groups(client, db):
    from tests.conftest import make_device, make_maintenance

    d1 = make_device(db, "Abc123")
    d2 = make_device(db, "abc123")
    make_device(db, "Unique01")
    make_maintenance(db, d1.id, "m1")
    make_maintenance(db, d2.id, "m2")
    db.commit()

    groups = client.get("/api/v1/duplicates").json()
    assert len(groups) == 1
    group = groups[0]
    assert group["serial_norm"] == "ABC123"
    assert group["variants"] == ["Abc123", "abc123"]
    assert group["device_count"] == 2
    assert group["maintenance_count"] == 2


def test_merge_moves_maintenances_and_removes_others(client, db):
    from tests.conftest import make_device, make_maintenance

    d1 = make_device(db, "A1B2C3")
    d2 = make_device(db, "a1b2c3")
    d3 = make_device(db, "A1b2c3")
    make_maintenance(db, d1.id, "d1-m")
    make_maintenance(db, d2.id, "d2-m")
    make_maintenance(db, d3.id, "d3-m")
    db.commit()

    r = client.post(
        "/api/v1/merge",
        json={"serial": "a1b2c3", "keep_device_id": str(d2.id)},
    )
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["kept_device_id"] == str(d2.id)
    assert set(result["removed_device_ids"]) == {str(d1.id), str(d3.id)}
    assert result["migrated_maintenance_count"] == 2

    # 检修全部可从保留 ID 查到
    detail = client.get(f"/api/v1/devices/{d2.id}").json()
    assert {m["description"] for m in detail["maintenances"]} == {
        "d1-m",
        "d2-m",
        "d3-m",
    }

    # 被移除设备的状态与指针
    db.expire_all()
    removed = db.get(Device, d1.id)
    assert removed.status == "removed"
    assert removed.merged_into_id == d2.id

    # 重号已清
    assert client.get("/api/v1/duplicates").json() == []

    # 向已移除 ID 登记检修报错
    r2 = client.post(
        f"/api/v1/devices/{d1.id}/maintenances",
        json={"description": "x"},
    )
    assert r2.status_code == 410
    assert r2.json()["merged_into_id"] == str(d2.id)


def test_merge_rolls_back_when_failed(db, monkeypatch):
    """模拟归并过程中失败：整组保持原状。"""
    from tests.conftest import make_device, make_maintenance
    from app.services import merge_devices

    d1 = make_device(db, "Roll01")
    d2 = make_device(db, "roll01")
    make_maintenance(db, d1.id, "m1")
    make_maintenance(db, d2.id, "m2")
    db.commit()

    def boom(self, *args, **kwargs):
        raise RuntimeError("simulated failure during merge")

    monkeypatch.setattr("sqlalchemy.orm.Session.flush", boom)

    with pytest.raises(RuntimeError):
        merge_devices(db, "roll01", d1.id)
    monkeypatch.undo()

    # 整组保持原状：两台设备仍在役，检修仍挂原设备
    db.expire_all()
    devices = list(
        db.scalars(
            select(Device).where(
                Device.serial_norm == normalize_serial("roll01")
            )
        )
    )
    assert {d.status for d in devices} == {"active"}
    assert len(devices) == 2
    maintenance_rows = db.execute(
        select(Maintenance.device_id, Maintenance.description)
    ).all()
    by_device: dict[uuid.UUID, list[str]] = {}
    for device_id, description in maintenance_rows:
        by_device.setdefault(device_id, []).append(description)
    assert by_device[d1.id] == ["m1"]
    assert by_device[d2.id] == ["m2"]

    # 回滚后服务恢复正常，归并可成功
    result = merge_devices(db, "roll01", d1.id)
    assert result["kept_device_id"] == d1.id


def test_merge_rejects_unknown_keep_id(client, db):
    from tests.conftest import make_device

    d1 = make_device(db, "Xy01")
    make_device(db, "xy01")
    db.commit()

    r = client.post(
        "/api/v1/merge",
        json={"serial": "xy01", "keep_device_id": str(uuid.uuid4())},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "no_duplicates"

    r2 = client.post(
        "/api/v1/merge",
        json={"serial": "nope99", "keep_device_id": str(d1.id)},
    )
    assert r2.status_code == 404


def test_concurrent_merge_and_maintenance(client, db):
    """归并与检修并发：检修若成功，之后一定能从保留 ID 查到。"""
    from tests.conftest import make_device, make_maintenance
    from app.database import SessionLocal

    d1 = make_device(db, "Con01")
    d2 = make_device(db, "con01")
    make_maintenance(db, d1.id, "old-1")
    make_maintenance(db, d2.id, "old-2")
    db.commit()

    ids = {"d1": d1.id, "d2": d2.id}
    errors: list[Exception] = []
    ready = threading.Barrier(2)

    def do_merge():
        ready.wait()
        with SessionLocal() as session:
            from app.services import merge_devices
            try:
                merge_devices(session, "con01", ids["d1"])
            except Exception as exc:  # 归并失败也记录，断言阶段排查
                errors.append(exc)

    def do_maintenance():
        ready.wait()
        with SessionLocal() as session:
            from app.services import add_maintenance
            try:
                add_maintenance(
                    session, ids["d2"], "concurrent-maintenance"
                )
            except Exception as exc:
                errors.append(exc)

    t1 = threading.Thread(target=do_merge)
    t2 = threading.Thread(target=do_maintenance)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    # 归并本身必须成功
    assert not any("merge" in str(e) for e in errors), errors

    # 归并完成：保留 d1
    db.expire_all()
    kept = db.get(Device, ids["d1"])
    removed = db.get(Device, ids["d2"])
    assert kept.status == "active"
    assert removed.status == "removed"
    assert removed.merged_into_id == kept.id

    rows = db.execute(
        select(Maintenance.description).where(Maintenance.device_id == kept.id)
    ).scalars().all()
    assert "old-1" in rows
    assert "old-2" in rows  # 归并把 d2 的旧记录迁到了保留 ID

    # 咨询锁决定两种合法时序之一：
    #   A. 检修先拿锁 -> 检修成功并提交，随后归并把该记录一并迁到保留 ID；
    #   B. 归并先拿锁 -> 检修排队后发现设备已移除，按规则报 DeviceRemovedError。
    if any(isinstance(e, DeviceRemovedError) for e in errors):
        assert "concurrent-maintenance" not in rows
    else:
        assert errors == [], errors
        assert "concurrent-maintenance" in rows
