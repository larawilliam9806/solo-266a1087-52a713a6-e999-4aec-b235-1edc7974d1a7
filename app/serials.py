"""序列号规则、归一化与基于 PostgreSQL 咨询锁的并发控制。"""
import hashlib
import re
from contextlib import contextmanager
from typing import Iterable
import uuid

from sqlalchemy import text
from sqlalchemy.orm import Session

# 序列号限英文字母和数字，至少一个字符
SERIAL_PATTERN = re.compile(r"^[A-Za-z0-9]+$")

# 单参数咨询锁的键空间切分：序列号锁与设备锁占用不同高字节区间，互不干扰
# 序列号锁键 = 0x01 前缀 + 序列号哈希 7 字节；设备锁键 = 0x02 前缀 + UUID 7 字节
ADVISORY_NS_SERIAL = 0x01
ADVISORY_NS_DEVICE = 0x02


def validate_serial(serial: str) -> str:
    if not isinstance(serial, str) or not SERIAL_PATTERN.fullmatch(serial):
        raise ValueError("序列号只能包含英文字母和数字，且不能为空")
    return serial


def normalize_serial(serial: str) -> str:
    """查重忽略大小写：统一归一化为大写。"""
    return serial.upper()


def advisory_lock_key(serial_norm: str) -> int:
    """把归一化序列号稳定映射为 pg_advisory_lock 使用的有符号 64 位整数。"""
    digest = hashlib.blake2b(
        serial_norm.encode("utf-8"), digest_size=7
    ).digest()
    value = (ADVISORY_NS_SERIAL << 56) | int.from_bytes(
        digest, byteorder="big"
    )
    # 最高位为 1 时转成负数，匹配 bigint 有符号范围
    return value - (1 << 64) if value >= (1 << 63) else value


def device_lock_key(device_id: uuid.UUID) -> int:
    """把设备 UUID 稳定映射为有符号 64 位整数（命名空间前缀 + 前 7 字节）。"""
    value = (ADVISORY_NS_DEVICE << 56) | int.from_bytes(
        device_id.bytes[:7], byteorder="big"
    )
    return value - (1 << 64) if value >= (1 << 63) else value


@contextmanager
def serial_xact_lock(session: Session, serial_norm: str):
    """事务级咨询锁：事务提交或回滚后自动释放，同序列号的写操作串行化。"""
    session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": advisory_lock_key(serial_norm)},
    )
    yield


@contextmanager
def device_xact_lock(session: Session, device_id: uuid.UUID):
    """设备级事务咨询锁：对同一设备的并发纠错串行化，只允许一笔成功。"""
    session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": device_lock_key(device_id)},
    )
    yield


@contextmanager
def serial_xact_locks_ordered(session: Session, serial_norms: Iterable[str]):
    """多把锁时按固定顺序获取，避免交叉加锁导致死锁。"""
    for norm in sorted(set(serial_norms)):
        session.execute(
            text("SELECT pg_advisory_xact_lock(:key)"),
            {"key": advisory_lock_key(norm)},
        )
    yield
