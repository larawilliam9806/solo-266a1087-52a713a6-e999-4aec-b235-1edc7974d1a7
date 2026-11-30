"""纠错并发不变量压测：同设备并发纠错、纠错与新登记争用同号。

两类不变量（真实线程并发，不假设先后）：
  A. 对同一被移除设备并发纠错 -> 恰好一笔成功，另一笔 correction_conflict；
  B. 纠错与新登记争用同一序列号（忽略大小写）-> 恰好一笔占用该序列号，
     库内在役设备序列号始终唯一。
"""
import threading

from sqlalchemy import select, text

from app.database import Base, SessionLocal, engine
from app.exceptions import (
    CorrectionConflictError,
    SerialConflictError,
)
from app.models import Device, Maintenance, STATUS_ACTIVE
from app.services import correct_merge

ROUNDS = 50


def _reset():
    with engine.begin() as conn:
        conn.execute(
            text(
                "TRUNCATE TABLE maintenance_transfers, merge_events, "
                "maintenances, devices RESTART IDENTITY CASCADE"
            )
        )


def setup_removed_pair(idx: int):
    """造一对重号设备并归并，返回 (保留ID, 被移除ID)，被移除设备带一条检修。"""
    with SessionLocal() as s:
        keep = Device(serial=f"Kk{idx}", serial_norm=f"KK{idx}")
        gone = Device(serial=f"kk{idx}", serial_norm=f"KK{idx}")
        s.add_all([keep, gone])
        s.flush()
        s.add(Maintenance(device_id=gone.id, description="gone-m"))
        s.add(Maintenance(device_id=keep.id, description="keep-m"))
        s.commit()
        keep_id, gone_id = keep.id, gone.id

    # 真实归并：gone 被移除，其检修迁到 keep，并写入归属记录
    with SessionLocal() as s:
        from app.services import merge_devices

        merge_devices(s, f"kk{idx}", keep_id)
    return keep_id, gone_id


def mode_a_concurrent_corrections(idx: int):
    _reset()
    keep_id, gone_id = setup_removed_pair(idx)
    barrier = threading.Barrier(2)
    outcomes: dict[str, object] = {}

    def do_correct(serial: str, key: str):
        barrier.wait()
        with SessionLocal() as s:
            try:
                result = correct_merge(s, gone_id, serial)
                outcomes[key] = result["serial"]
            except CorrectionConflictError as exc:
                outcomes[key] = exc

    threads = [
        threading.Thread(target=do_correct, args=(f"Win{idx}", "first")),
        threading.Thread(target=do_correct, args=(f"Lose{idx}", "second")),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    # 恰好一笔成功
    successes = [v for v in outcomes.values() if not isinstance(v, Exception)]
    conflicts = [v for v in outcomes.values() if isinstance(v, CorrectionConflictError)]
    assert len(successes) == 1, outcomes
    assert len(conflicts) == 1, outcomes

    with SessionLocal() as s:
        device = s.get(Device, gone_id)
        assert device.status == STATUS_ACTIVE
        assert device.serial == successes[0]
        # 设备恢复后其原检修迁回，且检修 ID 不变
        rows = list(
            s.scalars(
                select(Maintenance).where(Maintenance.device_id == gone_id)
            )
        )
        assert [m.description for m in rows] == ["gone-m"]


def mode_b_correction_vs_registration(idx: int):
    _reset()
    keep_id, gone_id = setup_removed_pair(idx)
    clash = f"Clash{idx}"
    barrier = threading.Barrier(2)
    outcomes: list[str] = []

    def do_correction():
        barrier.wait()
        with SessionLocal() as s:
            try:
                correct_merge(s, gone_id, clash)
                outcomes.append("correction-ok")
            except CorrectionConflictError:
                outcomes.append("correction-conflict")

    def do_registration():
        barrier.wait()
        with SessionLocal() as s:
            try:
                from app.services import register_device

                # 用大小写变体争用同一序列号，验证忽略大小写的互斥
                register_device(s, clash.swapcase())
                outcomes.append("register-ok")
            except SerialConflictError:
                outcomes.append("register-conflict")

    threads = [
        threading.Thread(target=do_correction),
        threading.Thread(target=do_registration),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(outcomes) in (
        ["correction-ok", "register-conflict"],
        ["correction-conflict", "register-ok"],
    ), outcomes

    # 库内不变量：同一序列号（忽略大小写）在役设备恰好一台
    with SessionLocal() as s:
        active = list(
            s.scalars(
                select(Device).where(
                    Device.serial_norm == clash.upper(),
                    Device.status == STATUS_ACTIVE,
                )
            )
        )
        assert len(active) == 1, outcomes


def main():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    idx = 0
    for _ in range(ROUNDS):
        mode_a_concurrent_corrections(idx)
        idx += 1
    for _ in range(ROUNDS):
        mode_b_correction_vs_registration(idx)
        idx += 1
    print(
        f"OK: 同设备并发纠错 {ROUNDS} 轮、纠错/登记争用同号 {ROUNDS} 轮，"
        "均只成功一笔且库内序列号唯一"
    )


if __name__ == "__main__":
    main()
