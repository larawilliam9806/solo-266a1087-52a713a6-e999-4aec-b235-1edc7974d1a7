"""pytest 公共夹具：独立测试库 + FastAPI TestClient。

运行方式：
    DATABASE_URL=postgresql+psycopg://app@/snm pytest
"""
import uuid

import pytest
from fastapi.testclient import TestClient

from app.database import Base, SessionLocal, engine
from app.main import app
from app.models import Device, Maintenance


@pytest.fixture(scope="session", autouse=True)
def _prepare_database():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean_tables():
    """每个用例前清空数据与遗留唯一索引，保证互相隔离。"""
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "DROP INDEX IF EXISTS ux_devices_serial_norm_active"
        )
        conn.exec_driver_sql(
            "TRUNCATE TABLE maintenance_transfers, merge_events, "
            "maintenances, devices RESTART IDENTITY CASCADE"
        )
    yield


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        # 必须回滚并关闭：残留的空闲事务会阻塞 CREATE INDEX CONCURRENTLY
        session.rollback()
        session.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_device(db, serial: str, status: str = "active", **kwargs) -> Device:
    device = Device(
        serial=serial,
        serial_norm=serial.upper(),
        status=status,
        **kwargs,
    )
    db.add(device)
    db.flush()
    return device


def make_maintenance(db, device_id: uuid.UUID, description: str = "检修") -> Maintenance:
    record = Maintenance(device_id=device_id, description=description)
    db.add(record)
    db.flush()
    return record
