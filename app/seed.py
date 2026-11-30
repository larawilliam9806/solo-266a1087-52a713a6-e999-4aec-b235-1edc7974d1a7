"""幂等初始化脚本：建表并写入重号样例数据。

样例序列号只使用英文字母和数字，故意用不同大小写制造重号：
  A1B2C3 / a1b2c3 / A1b2c3   同一台设备被登记三次
  Pump007 / pump007          同一台设备被登记两次
  Z9Z9Z9                     正常无重号设备
"""
import time

from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.database import Base, SessionLocal, engine
from app.models import Device, Maintenance

# (原始序列号, 检修描述列表)；故意保留不同大小写制造重号
SAMPLE_DEVICES = [
    ("A1B2C3", ["首次巡检正常", "更换滤芯"]),
    ("a1b2c3", ["例行检修：校准压力传感器"]),
    ("A1b2c3", ["季度保养"]),
    ("Pump007", ["电机温度偏高，已复测"]),
    ("pump007", ["更换密封圈"]),
    ("Z9Z9Z9", ["无重号对照设备，仅一条检修记录"]),
]


def wait_for_database(max_attempts: int = 30, delay: float = 1.0) -> None:
    for attempt in range(1, max_attempts + 1):
        try:
            with engine.connect() as conn:
                conn.exec_driver_sql("SELECT 1")
            return
        except OperationalError:
            if attempt == max_attempts:
                raise
            time.sleep(delay)


def seed() -> None:
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as session:
        # 幂等：已有任何设备数据则跳过
        existing = session.scalar(select(Device.id).limit(1))
        if existing is not None:
            print("seed: 数据已存在，跳过样例写入")
            return

        for serial, descriptions in SAMPLE_DEVICES:
            device = Device(serial=serial, serial_norm=serial.upper())
            session.add(device)
            session.flush()
            for description in descriptions:
                session.add(
                    Maintenance(device_id=device.id, description=description)
                )
        session.commit()
        print(f"seed: 写入 {len(SAMPLE_DEVICES)} 台样例设备（含重号组）")


if __name__ == "__main__":
    wait_for_database()
    seed()
