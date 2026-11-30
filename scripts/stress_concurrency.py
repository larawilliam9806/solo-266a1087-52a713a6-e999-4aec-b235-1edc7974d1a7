"""并发交错的确定性验证（顺序模拟两种加锁时序）+ 真实并发抽测。

模式 A（检修先拿锁提交，归并后拿锁）：
    先 add_maintenance 再 merge -> 检修成功且最终能从保留 ID 查到。
模式 B（归并先拿锁提交，检修后拿锁）：
    先 merge 再 add_maintenance -> 检修拿到锁后发现设备已移除，报 DeviceRemovedError。

真实线程并发（不保证先后）由 stress_concurrency_threads.py 验证不变量。
"""
import threading

from sqlalchemy import select

from app.database import Base, SessionLocal, engine
from app.exceptions import DeviceRemovedError
from app.models import Device, Maintenance
from app.services import add_maintenance, merge_devices

ROUNDS = 50


def setup_pair(idx: int):
    with SessionLocal() as s:
        d1 = Device(serial=f"Dd{idx}", serial_norm=f"DD{idx}")
        d2 = Device(serial=f"dd{idx}", serial_norm=f"DD{idx}")
        s.add_all([d1, d2])
        s.flush()
        s.add(Maintenance(device_id=d1.id, description="old-1"))
        s.add(Maintenance(device_id=d2.id, description="old-2"))
        s.commit()
        return d1.id, d2.id


def check_end_state(d1_id, d2_id, idx, expect_new: bool):
    with SessionLocal() as s:
        kept = s.get(Device, d1_id)
        gone = s.get(Device, d2_id)
        assert kept.status == "active"
        assert gone.status == "removed" and gone.merged_into_id == d1_id
        rows = s.scalars(
            select(Maintenance.description).where(
                Maintenance.device_id == d1_id
            )
        ).all()
        assert "old-1" in rows and "old-2" in rows
        assert (f"new-{idx}" in rows) is expect_new


def mode_a_maint_first(idx: int):
    d1_id, d2_id = setup_pair(idx)
    with SessionLocal() as s:
        record = add_maintenance(s, d2_id, f"new-{idx}")
        assert record.device_id == d2_id
    with SessionLocal() as s:
        result = merge_devices(s, f"dd{idx}", d1_id)
        assert result["migrated_maintenance_count"] == 2  # old-2 与 new
    check_end_state(d1_id, d2_id, idx, expect_new=True)


def mode_b_merge_first(idx: int):
    d1_id, d2_id = setup_pair(idx)
    with SessionLocal() as s:
        merge_devices(s, f"dd{idx}", d1_id)
    with SessionLocal() as s:
        try:
            add_maintenance(s, d2_id, f"new-{idx}")
        except DeviceRemovedError as exc:
            assert exc.merged_into_id == d1_id
        else:
            raise AssertionError("向已移除设备登记检修应当被拒绝")
    check_end_state(d1_id, d2_id, idx, expect_new=False)


def threaded_smoke(idx: int):
    """真实线程并发：只校验不变量，不假设先后。"""
    d1_id, d2_id = setup_pair(idx)
    barrier = threading.Barrier(2)
    outcomes: dict[str, object] = {}

    def do_merge():
        barrier.wait()
        with SessionLocal() as s:
            try:
                merge_devices(s, f"dd{idx}", d1_id)
                outcomes["merge"] = "ok"
            except Exception as exc:  # noqa: BLE001
                outcomes["merge"] = exc

    def do_maint():
        barrier.wait()
        with SessionLocal() as s:
            try:
                add_maintenance(s, d2_id, f"new-{idx}")
                outcomes["maint"] = "ok"
            except DeviceRemovedError:
                outcomes["maint"] = "removed"
            except Exception as exc:  # noqa: BLE001
                outcomes["maint"] = exc

    threads = [threading.Thread(target=do_merge), threading.Thread(target=do_maint)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert outcomes["merge"] == "ok", outcomes
    assert outcomes["maint"] in ("ok", "removed"), outcomes
    check_end_state(
        d1_id, d2_id, idx, expect_new=(outcomes["maint"] == "ok")
    )


def main():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    idx = 0
    for _ in range(ROUNDS):
        mode_a_maint_first(idx)
        idx += 1
    for _ in range(ROUNDS):
        mode_b_merge_first(idx)
        idx += 1
    for _ in range(ROUNDS):
        threaded_smoke(idx)
        idx += 1
    print(
        f"OK: 检修先提交 {ROUNDS} 轮、归并先提交 {ROUNDS} 轮、"
        f"真实线程并发 {ROUNDS} 轮，全部符合预期"
    )


if __name__ == "__main__":
    main()
