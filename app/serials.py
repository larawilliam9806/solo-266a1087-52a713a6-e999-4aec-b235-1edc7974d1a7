"""序列号规则、归一化与基于 PostgreSQL 咨询锁的并发控制。"""
import hashlib
import re
from contextlib import contextmanager
from typing import Iterable

from sqlalchemy import text
from sqlalchemy.orm import Session

# 序列号限英文字母和数字，至少一个字符
SERIAL_PATTERN = re.compile(r"^[A-Za-z0-9]+$")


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
        serial_norm.encode("utf-8"), digest_size=8
    ).digest()
    return int.from_bytes(digest, byteorder="big", signed=True)


@contextmanager
def serial_xact_lock(session: Session, serial_norm: str):
    """事务级咨询锁：事务提交或回滚后自动释放，同序列号的写操作串行化。"""
    session.execute(
        text("SELECT pg_advisory_xact_lock(:key)"),
        {"key": advisory_lock_key(serial_norm)},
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
