"""误归并纠错：恢复设备、检修原样迁回、旧归并拒绝、并发冲突与原子性。"""
import threading
import uuid

import pytest
from sqlalchemy import select

from app.database import SessionLocal
from app.exceptions import (
    CorrectionConflictError,
    MergeNotTrackedError,
    SerialConflictError,
)
from app.models import (
    STATUS_ACTIVE,
    STATUS_REMOVED,
    Device,
    Maintenance,
    MaintenanceTransfer,
    MergeEvent,
)


def _setup_merge(client, db, serials, keep_index, descriptions=None):
    """造一组重号设备并归并，返回 (保留设备, 被移除设备列表, 检修描述映射)。"""
    from tests.conftest import make_device, make_maintenance

    devices = [make_device(db, s) for s in serials]
    descriptions = descriptions or {}
    for idx, device in enumerate(devices):
        for desc in descriptions.get(idx, []):
            make_maintenance(db, device.id, desc)
    db.commit()

    r = client.post(
        "/api/v1/merge",
        json={"serial": serials[0], "keep_device_id": str(devices[keep_index].id)},
    )
    assert r.status_code == 200, r.text
    keep = devices[keep_index]
    removed = [d for d in devices if d.id != keep.id]
    return keep, removed


def test_merge_records_transfer_provenance(client, db):
    """归并时为每条迁出检修记录原设备归属，并建立归并事件。"""
    keep, removed = _setup_merge(
        client,
        db,
        ["Cor01", "cor01"],
        keep_index=1,
        descriptions={0: ["r-m1", "r-m2"], 1: ["k-m1"]},
    )
    db.expire_all()

    events = list(db.scalars(select(MergeEvent)))
    assert len(events) == 1
    event = events[0]
    assert event.serial_norm == "COR01"
    assert event.kept_device_id == keep.id

    gone = db.get(Device, removed[0].id)
    assert gone.status == STATUS_REMOVED
    assert gone.merge_event_id == event.id

    transfers = list(
        db.scalars(
            select(MaintenanceTransfer).where(
                MaintenanceTransfer.source_device_id == removed[0].id
            )
        )
    )
    assert {t.maintenance_id for t in transfers} == {
        m.id
        for m in db.scalars(
            select(Maintenance).where(
                Maintenance.description.in_(["r-m1", "r-m2"])
            )
        )
    }
    assert all(t.target_device_id == keep.id for t in transfers)


def test_correction_restores_device_and_moves_back_only_its_maintenances(client, db):
    """纠错：沿用原 ID 恢复设备，只迁回该设备当时移出的检修，检修 ID 不变。"""
    keep, removed = _setup_merge(
        client,
        db,
        ["Cor02", "cOR02", "COR02"],
        keep_index=0,
        descriptions={
            0: ["keep-m"],
            1: ["gone1-a", "gone1-b"],
            2: ["gone2-a"],
        },
    )
    target = removed[0]  # 恢复第二台设备
    moved_ids = {
        m.id
        for m in db.scalars(
            select(Maintenance).where(
                Maintenance.description.in_(["gone1-a", "gone1-b"])
            )
        )
    }
    db.commit()

    # 归并后给保留设备补录检修：纠错期间无需等待，且纠错不应动它
    r_extra = client.post(
        f"/api/v1/devices/{keep.id}/maintenances",
        json={"description": "after-merge-extra"},
    )
    assert r_extra.status_code == 201, r_extra.text
    extra_id = r_extra.json()["id"]

    r = client.post(
        "/api/v1/corrections",
        json={
            "removed_device_id": str(target.id),
            "new_serial": "Verified02",
        },
    )
    assert r.status_code == 200, r.text
    result = r.json()
    assert result["restored_device_id"] == str(target.id)  # 沿用原 ID
    assert result["serial"] == "Verified02"
    assert result["serial_norm"] == "VERIFIED02"
    assert result["status"] == STATUS_ACTIVE
    assert result["moved_back_count"] == 2
    assert set(result["moved_back_maintenance_ids"]) == {str(i) for i in moved_ids}

    db.expire_all()
    restored = db.get(Device, target.id)
    assert restored.status == STATUS_ACTIVE
    assert restored.serial == "Verified02"
    assert restored.merged_into_id is None
    assert restored.merge_event_id is None

    # 检修 ID 保持不变，归属已迁回
    back = list(
        db.scalars(select(Maintenance).where(Maintenance.device_id == target.id))
    )
    assert {m.id for m in back} == moved_ids
    assert {m.description for m in back} == {"gone1-a", "gone1-b"}

    # 保留设备：自身检修、另一台被移除设备的检修、补录检修都还在
    keep_rows = list(
        db.scalars(select(Maintenance).where(Maintenance.device_id == keep.id))
    )
    keep_descs = {m.description for m in keep_rows}
    assert "keep-m" in keep_descs
    assert "gone2-a" in keep_descs
    assert "after-merge-extra" in keep_descs
    assert all(m.id != uuid.UUID(extra_id) or m.device_id == keep.id for m in keep_rows)

    # 另一台被移除设备不受本次纠错影响
    other_gone = db.get(Device, removed[1].id)
    assert other_gone.status == STATUS_REMOVED


def test_correction_keeps_maintenance_ids_immutable(client, db):
    """迁回的检修记录 ID 与创建时间保持不变。"""
    keep, removed = _setup_merge(
        client, db, ["Cor03", "cor03"], 0, descriptions={1: ["only-m"]}
    )
    record = db.scalar(select(Maintenance).where(Maintenance.description == "only-m"))
    original_id, original_created = record.id, record.created_at
    db.commit()

    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(removed[0].id), "new_serial": "NewId03"},
    )
    assert r.status_code == 200, r.text

    db.expire_all()
    again = db.get(Maintenance, original_id)
    assert again.id == original_id
    assert again.created_at == original_created
    assert again.device_id == removed[0].id


def test_correction_conflicts_on_case_insensitive_serial(client, db):
    """核实后的新序列号与在役设备撞号（忽略大小写）-> 409，归并结果不变。"""
    keep, removed = _setup_merge(client, db, ["Cor04", "cor04"], 0)
    # 另一台在役设备占用 verified04
    other = client.post("/api/v1/devices", json={"serial": "Verified04"}).json()

    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(removed[0].id), "new_serial": "VERIFIED04"},
    )
    assert r.status_code == 409
    body = r.json()
    assert body["code"] == "correction_conflict"
    assert body["existing_device_id"] == other["id"]

    db.expire_all()
    gone = db.get(Device, removed[0].id)
    assert gone.status == STATUS_REMOVED  # 保持原归并结果


def test_correction_unknown_device_404(client, db):
    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(uuid.uuid4()), "new_serial": "X1"},
    )
    assert r.status_code == 404
    assert r.json()["code"] == "device_not_found"


def test_correction_on_active_device_rejected(client, db):
    from tests.conftest import make_device

    device = make_device(db, "Alive10")
    db.commit()
    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(device.id), "new_serial": "Other10"},
    )
    assert r.status_code == 409
    assert r.json()["code"] == "correction_conflict"


def test_correction_rejects_legacy_merge_without_provenance(client, db):
    """缺少归属记录的旧归并（无归并事件）明确拒绝纠错。"""
    from tests.conftest import make_device

    legacy = make_device(
        db,
        "Legacy01",
        status=STATUS_REMOVED,
        merged_into_id=None,
        merge_event_id=None,
    )
    db.commit()

    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(legacy.id), "new_serial": "Fixed01"},
    )
    assert r.status_code == 409
    assert r.json()["code"] == "merge_not_tracked"

    # 服务层同样抛出领域异常
    with SessionLocal() as session:
        with pytest.raises(MergeNotTrackedError):
            from app.services import correct_merge

            correct_merge(session, legacy.id, "Fixed02")


def test_correction_invalid_serial_422(client, db):
    keep, removed = _setup_merge(client, db, ["Cor05", "cor05"], 0)
    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(removed[0].id), "new_serial": "bad-serial"},
    )
    assert r.status_code == 422


def test_correction_rolls_back_on_failure(db, monkeypatch):
    """纠错过程中失败：设备恢复与检修迁回一起回滚，保持原归并结果。"""
    from tests.conftest import make_device, make_maintenance
    from app.services import correct_merge, merge_devices

    keep = make_device(db, "Roll10")
    gone = make_device(db, "roll10")
    make_maintenance(db, gone.id, "gone-m")
    make_maintenance(db, keep.id, "keep-m")
    db.commit()
    merge_devices(db, "roll10", keep.id)

    def boom(self, *args, **kwargs):
        raise RuntimeError("simulated failure during correction")

    monkeypatch.setattr("sqlalchemy.orm.Session.flush", boom)
    with pytest.raises(RuntimeError):
        correct_merge(db, gone.id, "Fixed10")
    monkeypatch.undo()

    db.expire_all()
    device = db.get(Device, gone.id)
    assert device.status == STATUS_REMOVED
    assert device.merge_event_id is not None
    # 检修仍挂在保留设备上
    rows = list(
        db.scalars(
            select(Maintenance.device_id).where(
                Maintenance.description == "gone-m"
            )
        )
    )
    assert rows == [keep.id]

    # 回滚后纠错可重试成功
    result = correct_merge(db, gone.id, "Fixed10")
    assert result["restored_device_id"] == gone.id
    assert result["moved_back_count"] == 1


def test_concurrent_corrections_same_device_only_one_succeeds(client, db):
    """对同一设备并发纠错：只允许一笔成功，另一笔报冲突。"""
    keep, removed = _setup_merge(
        client, db, ["Race10", "race10"], 0, descriptions={1: ["m"]}
    )
    target_id = removed[0].id
    outcomes: list[tuple[str, int]] = []
    barrier = threading.Barrier(2)

    def worker(serial: str):
        barrier.wait()
        with SessionLocal() as session:
            from app.services import correct_merge

            try:
                correct_merge(session, target_id, serial)
                outcomes.append((serial, 200))
            except CorrectionConflictError:
                outcomes.append((serial, 409))
            except Exception as exc:  # noqa: BLE001
                outcomes.append((serial, -1))
                pytest.fail(f"意外异常: {exc!r}")

    threads = [
        threading.Thread(target=worker, args=("Win10",)),
        threading.Thread(target=worker, args=("Lose10",)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    statuses = sorted(code for _, code in outcomes)
    assert statuses == [200, 409], outcomes

    db.expire_all()
    device = db.get(Device, target_id)
    assert device.status == STATUS_ACTIVE
    winner_serial = next(s for s, code in outcomes if code == 200)
    assert device.serial == winner_serial


def test_concurrent_correction_and_registration_same_serial(client, db):
    """纠错与新登记争用同一序列号（忽略大小写）：只允许一笔成功。"""
    keep, removed = _setup_merge(
        client, db, ["Race20", "race20"], 0, descriptions={1: ["m"]}
    )
    target_id = removed[0].id
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def do_correction():
        barrier.wait()
        with SessionLocal() as session:
            from app.services import correct_merge

            try:
                correct_merge(session, target_id, "Clash20")
                outcomes.append("correction-ok")
            except CorrectionConflictError:
                outcomes.append("correction-conflict")

    def do_registration():
        barrier.wait()
        with SessionLocal() as session:
            from app.services import register_device

            try:
                register_device(session, "cLaSh20")
                outcomes.append("register-ok")
            except SerialConflictError:
                outcomes.append("register-conflict")

    threads = [threading.Thread(target=do_correction), threading.Thread(target=do_registration)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) in (
        ["correction-ok", "register-conflict"],
        ["correction-conflict", "register-ok"],
    ), outcomes

    db.expire_all()
    active = list(
        db.scalars(
            select(Device).where(
                Device.serial_norm == "CLASH20",
                Device.status == STATUS_ACTIVE,
            )
        )
    )
    assert len(active) == 1  # 库级唯一性：同序列号在役设备只有一台


def test_correction_works_with_unique_index_enabled(client, db):
    """唯一索引启用后纠错仍成功，且索引始终生效（恢复设备占用唯一值）。"""
    keep, removed = _setup_merge(
        client, db, ["Race30", "race30"], 0, descriptions={1: ["m"]}
    )
    # 重号已清零，启用库级唯一索引
    r = client.post("/api/v1/unique-constraint/enable")
    assert r.status_code == 200, r.text

    r2 = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(removed[0].id), "new_serial": "Fixed30"},
    )
    assert r2.status_code == 200, r2.text

    status = client.get("/api/v1/unique-constraint").json()
    assert status["exists"] and status["is_valid"] and status["is_unique"]

    # 索引仍在兜底：同号再登记被拒
    conflict = client.post("/api/v1/devices", json={"serial": "fixed30"})
    assert conflict.status_code == 409


def test_correction_device_without_maintenances(client, db):
    """被移除设备归并时没有检修：恢复成功，迁回数为 0，事件指针仍用于校验。"""
    keep, removed = _setup_merge(client, db, ["Empty01", "empty01"], 0)
    r = client.post(
        "/api/v1/corrections",
        json={"removed_device_id": str(removed[0].id), "new_serial": "Filled01"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["moved_back_count"] == 0
    assert r.json()["moved_back_maintenance_ids"] == []

    db.expire_all()
    assert db.get(Device, removed[0].id).status == STATUS_ACTIVE
