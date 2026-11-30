"""HTTP 路由。"""
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import services
from app.database import get_db
from app.schemas import (
    CorrectionRequest,
    CorrectionResult,
    DeviceCreate,
    DeviceDetail,
    DeviceOut,
    DuplicateGroup,
    MaintenanceCreate,
    MaintenanceOut,
    MergeRequest,
    MergeResult,
    UniqueConstraintStatus,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------
@router.post("/devices", response_model=DeviceOut, status_code=201)
def create_device(payload: DeviceCreate, db: Session = Depends(get_db)):
    return services.register_device(db, payload.serial)


@router.get("/devices", response_model=list[DeviceOut])
def list_devices(
    include_removed: bool = Query(False, description="是否包含已归并移除的设备"),
    db: Session = Depends(get_db),
):
    return services.list_devices(db, include_removed=include_removed)


@router.get("/devices/{device_id}", response_model=DeviceDetail)
def get_device(device_id: uuid.UUID, db: Session = Depends(get_db)):
    return services.get_device_detail(db, device_id)


# ---------------------------------------------------------------------------
# 检修
# ---------------------------------------------------------------------------
@router.post(
    "/devices/{device_id}/maintenances",
    response_model=MaintenanceOut,
    status_code=201,
)
def add_maintenance(
    device_id: uuid.UUID,
    payload: MaintenanceCreate,
    db: Session = Depends(get_db),
):
    return services.add_maintenance(db, device_id, payload.description)


# ---------------------------------------------------------------------------
# 重号查询与归并
# ---------------------------------------------------------------------------
@router.get("/duplicates", response_model=list[DuplicateGroup])
def get_duplicates(db: Session = Depends(get_db)):
    return services.find_duplicate_groups(db)


@router.post("/merge", response_model=MergeResult)
def merge_devices(payload: MergeRequest, db: Session = Depends(get_db)):
    return services.merge_devices(db, payload.serial, payload.keep_device_id)


@router.post("/corrections", response_model=CorrectionResult)
def correct_merge(payload: CorrectionRequest, db: Session = Depends(get_db)):
    """纠正误归并：恢复被移除的设备（沿用原 ID）并迁回其当时移出的检修。"""
    return services.correct_merge(
        db, payload.removed_device_id, payload.new_serial
    )


# ---------------------------------------------------------------------------
# 数据库级唯一约束
# ---------------------------------------------------------------------------
@router.get("/unique-constraint", response_model=UniqueConstraintStatus)
def unique_constraint_status(db: Session = Depends(get_db)):
    return services.get_unique_index_status(db)


@router.post("/unique-constraint/enable", response_model=UniqueConstraintStatus)
def enable_unique_constraint(db: Session = Depends(get_db)):
    return services.enable_unique_constraint(db)
