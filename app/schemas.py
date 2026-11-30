"""Pydantic 请求 / 响应模型。"""
import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator

from app.serials import validate_serial


class DeviceCreate(BaseModel):
    serial: str = Field(..., min_length=1, max_length=128, description="设备序列号")

    @field_validator("serial")
    @classmethod
    def _check_serial(cls, value: str) -> str:
        return validate_serial(value)


class MaintenanceCreate(BaseModel):
    description: str = Field(..., min_length=1, description="检修内容")


class MaintenanceOut(BaseModel):
    id: uuid.UUID
    device_id: uuid.UUID
    description: str
    created_at: datetime

    model_config = {"from_attributes": True}


class DeviceOut(BaseModel):
    id: uuid.UUID
    serial: str
    serial_norm: str
    status: str
    merged_into_id: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class DeviceDetail(DeviceOut):
    maintenances: list[MaintenanceOut] = Field(default_factory=list)


class MergeRequest(BaseModel):
    serial: str = Field(..., min_length=1, max_length=128)
    keep_device_id: uuid.UUID

    @field_validator("serial")
    @classmethod
    def _check_serial(cls, value: str) -> str:
        return validate_serial(value)


class MergeResult(BaseModel):
    kept_device_id: uuid.UUID
    removed_device_ids: list[uuid.UUID]
    migrated_maintenance_count: int


class DuplicateGroup(BaseModel):
    serial_norm: str
    variants: list[str]
    device_count: int
    maintenance_count: int
    devices: list[DeviceOut]


class UniqueConstraintStatus(BaseModel):
    index_name: str
    exists: bool
    is_valid: bool
    is_unique: bool
