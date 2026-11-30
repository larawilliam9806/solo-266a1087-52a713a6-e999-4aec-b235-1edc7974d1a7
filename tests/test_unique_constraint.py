"""数据库级唯一约束：启用前拦截、CONCURRENTLY 启用、启用后双重拦截、可重试。

注意：CREATE INDEX CONCURRENTLY 会等待所有在跑事务结束，因此本文件不使用
长生命周期的 db 夹具，所有直连操作都用短生命周期会话，用完立即关闭。
"""
import psycopg
import pytest
from sqlalchemy import text

from app.config import DATABASE_URL, UNIQUE_INDEX_NAME
from app.database import SessionLocal, engine
from app.models import Device, STATUS_ACTIVE

RAW_URL = DATABASE_URL.replace("postgresql+psycopg://", "postgresql://")


def _index_info() -> dict:
    with engine.connect() as conn:
        row = conn.execute(
            text(
                """
                SELECT i.indisunique, i.indisvalid
                FROM pg_index i
                JOIN pg_class c ON c.oid = i.indexrelid
                WHERE c.relname = :name
                """
            ),
            {"name": UNIQUE_INDEX_NAME},
        ).first()
    if row is None:
        return {"exists": False}
    return {"exists": True, "unique": row[0], "valid": row[1]}


def _create_device(serial: str) -> str:
    """用短会话直接造在役设备，返回设备 ID。"""
    with SessionLocal() as session:
        device = Device(
            serial=serial,
            serial_norm=serial.upper(),
            status=STATUS_ACTIVE,
        )
        session.add(device)
        session.commit()
        return str(device.id)


def test_enable_rejected_while_duplicates_remain(client):
    _create_device("Dup01")
    _create_device("dup01")

    r = client.post("/api/v1/unique-constraint/enable")
    assert r.status_code == 409
    assert r.json()["code"] == "duplicates_remaining"
    assert _index_info() == {"exists": False}


def test_enable_succeeds_after_merge_and_blocks_new_duplicates(client):
    d1 = _create_device("Dup02")
    d2 = _create_device("dup02")

    # 清重号
    r = client.post(
        "/api/v1/merge",
        json={"serial": "dup02", "keep_device_id": d1},
    )
    assert r.status_code == 200

    # 启用期间照常登记（新序列号，不冲突）
    before = client.post("/api/v1/devices", json={"serial": "New001"})
    assert before.status_code == 201

    r2 = client.post("/api/v1/unique-constraint/enable")
    assert r2.status_code == 200, r2.text
    assert _index_info() == {"exists": True, "unique": True, "valid": True}

    # 状态查询
    status = client.get("/api/v1/unique-constraint").json()
    assert status["exists"] is True and status["is_valid"] is True

    # 启用后照常登记新号
    ok = client.post("/api/v1/devices", json={"serial": "New002"})
    assert ok.status_code == 201

    # 忽略大小写的重号：应用层先拦截（409）
    conflict = client.post("/api/v1/devices", json={"serial": "NEW001"})
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "serial_conflict"

    # 数据库层兜底：直接构造同 norm 在役设备会撞唯一索引
    from sqlalchemy.exc import IntegrityError

    with SessionLocal() as session:
        session.add(
            Device(
                serial="new001",
                serial_norm="NEW001",
                status=STATUS_ACTIVE,
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()

    # 被移除设备不占用唯一值；保留方仍在役时同号登记依旧冲突
    with SessionLocal() as session:
        removed = session.get(Device, _uuid(d2))
        assert removed.status == "removed"
    re_register = client.post("/api/v1/devices", json={"serial": "DUP02"})
    assert re_register.status_code == 409


def _uuid(value: str):
    import uuid

    return uuid.UUID(value)


def test_enable_is_idempotent_and_retriable(client):
    _create_device("Solo01")

    # 造一组重号，让 CONCURRENTLY 建索引失败，模拟遗留的 invalid 索引
    _create_device("Inv01")
    _create_device("inv01")

    with psycopg.connect(RAW_URL, autocommit=True) as raw:
        raw.execute(f"DROP INDEX IF EXISTS {UNIQUE_INDEX_NAME}")
        with pytest.raises(psycopg.errors.UniqueViolation):
            raw.execute(
                f"CREATE UNIQUE INDEX CONCURRENTLY {UNIQUE_INDEX_NAME} "
                "ON devices (serial_norm) WHERE status = 'active'"
            )
    assert _index_info()["valid"] is False

    # 有重号时启用被拒绝，接口可重试且不会破坏现状
    blocked = client.post("/api/v1/unique-constraint/enable")
    assert blocked.status_code == 409
    assert _index_info()["valid"] is False

    # 清掉重号后重试：接口自动 DROP 掉 invalid 索引并重建成功
    groups = client.get("/api/v1/duplicates").json()
    keep = groups[0]["devices"][0]["id"]
    merged = client.post(
        "/api/v1/merge",
        json={"serial": "inv01", "keep_device_id": keep},
    )
    assert merged.status_code == 200

    retry = client.post("/api/v1/unique-constraint/enable")
    assert retry.status_code == 200, retry.text
    assert _index_info()["valid"] is True

    # 已启用时重复调用幂等
    again = client.post("/api/v1/unique-constraint/enable")
    assert again.status_code == 200
    assert _index_info() == {"exists": True, "unique": True, "valid": True}


def test_enable_does_not_leak_autocommit_into_pool(client):
    """启用唯一索引借用的 autocommit 连接归还池时必须复位。

    回归保护：曾因未复位 autocommit，导致复用该连接的请求运行在 autocommit
    模式，事务级咨询锁在每条语句后立即释放，并发登记失去串行化而落库重号。
    """
    _create_device("Leak01")
    r = client.post("/api/v1/unique-constraint/enable")
    assert r.status_code == 200, r.text

    # 从池中取连接：底层 psycopg 连接的 autocommit 必须为默认的 False
    conn = engine.connect()
    try:
        raw = conn.connection.dbapi_connection
        assert raw.autocommit is False
    finally:
        conn.close()

    # 启用后立即并发登记同号，仍然只允许一笔成功（咨询锁正常互斥）
    import threading

    results: list[int] = []
    barrier = threading.Barrier(12)

    def worker():
        barrier.wait()
        results.append(
            client.post("/api/v1/devices", json={"serial": "LeakRace"}).status_code
        )

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results).count(201) == 1
    assert sorted(results).count(409) == 11
