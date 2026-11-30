"""ORM 模型：设备与检修记录。"""
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

STATUS_ACTIVE = "active"
STATUS_REMOVED = "removed"


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        # 普通索引，加速按归一化序列号查重；重号清零后可再建唯一索引
        Index("ix_devices_serial_norm", "serial_norm"),
        Index("ix_devices_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # 登记时的原始序列号（保留大小写）
    serial: Mapped[str] = mapped_column(String(128), nullable=False)
    # 归一化序列号（大写），查重忽略大小写
    serial_norm: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_ACTIVE
    )
    # 被归并移除时，记录保留方设备 ID
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    maintenances: Mapped[list["Maintenance"]] = relationship(
        back_populates="device", lazy="selectin"
    )


class Maintenance(Base):
    __tablename__ = "maintenances"
    __table_args__ = (
        Index("ix_maintenances_device_id", "device_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="RESTRICT"),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    device: Mapped[Device] = relationship(back_populates="maintenances")
