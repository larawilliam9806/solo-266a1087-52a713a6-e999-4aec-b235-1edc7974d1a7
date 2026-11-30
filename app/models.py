"""ORM 模型：设备、检修记录、归并事件与检修迁出归属记录。"""
import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    Uuid,
    func,
)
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
    # 被归并移除时所属的归并事件；为空说明是缺少归属记录的旧归并，拒绝纠错。
    # use_alter：与 merge_events.kept_device_id 构成表间循环外键，
    # 该约束在所有表建好后通过 ALTER TABLE 补充。
    merge_event_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            "merge_events.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_devices_merge_event_id",
        ),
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


class MergeEvent(Base):
    """一次归并操作：同序列号重号组合并到一台保留设备。"""

    __tablename__ = "merge_events"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    serial_norm: Mapped[str] = mapped_column(String(128), nullable=False)
    kept_device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    transfers: Mapped[list["MaintenanceTransfer"]] = relationship(
        back_populates="merge_event", lazy="selectin"
    )


class MaintenanceTransfer(Base):
    """归并时每条迁出检修的归属记录：检修从哪台设备迁出、迁到哪台保留设备。

    纠错恢复设备时据此把该设备当时移出的检修原样迁回（检修 ID 保持不变）。
    记录只追加、不修改，作为完整审计轨迹。
    """

    __tablename__ = "maintenance_transfers"
    __table_args__ = (
        Index("ix_maintenance_transfers_event", "merge_event_id"),
        Index("ix_maintenance_transfers_source", "source_device_id"),
        Index(
            "ix_maintenance_transfers_maintenance",
            "maintenance_id",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    merge_event_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("merge_events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    maintenance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("maintenances.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # 迁出前检修原本归属的设备 ID（即被移除的设备）
    source_device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="RESTRICT"),
        nullable=False,
    )
    # 归并当时迁入的保留设备 ID
    target_device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    merge_event: Mapped[MergeEvent] = relationship(back_populates="transfers")
