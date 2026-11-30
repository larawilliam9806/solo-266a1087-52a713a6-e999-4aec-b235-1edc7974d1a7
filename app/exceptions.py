"""领域异常，由路由层统一翻译成 HTTP 响应。"""


class DomainError(Exception):
    """业务错误基类。"""

    code = "domain_error"
    http_status = 400


class InvalidSerialError(DomainError):
    code = "invalid_serial"
    http_status = 422


class SerialConflictError(DomainError):
    """已有号（忽略大小写）拒绝新登记。"""

    code = "serial_conflict"
    http_status = 409

    def __init__(self, message: str, *, existing_device_id):
        super().__init__(message)
        self.existing_device_id = existing_device_id


class DeviceNotFoundError(DomainError):
    code = "device_not_found"
    http_status = 404


class DeviceRemovedError(DomainError):
    """向已移除的 ID 登记检修时抛出。"""

    code = "device_removed"
    http_status = 410

    def __init__(self, message: str, *, merged_into_id=None):
        super().__init__(message)
        self.merged_into_id = merged_into_id


class NoDuplicatesError(DomainError):
    """指定序列号下没有重号组，或保留 ID 不在组内。"""

    code = "no_duplicates"
    http_status = 404


class DuplicatesRemainingError(DomainError):
    """启用数据库唯一约束前发现仍有重号。"""

    code = "duplicates_remaining"
    http_status = 409


class UniqueIndexBuildError(DomainError):
    code = "unique_index_build_failed"
    http_status = 409


class CorrectionConflictError(DomainError):
    """纠错冲突：设备状态不允许纠错，或核实后的新序列号与在役设备冲突。"""

    code = "correction_conflict"
    http_status = 409

    def __init__(self, message: str, *, existing_device_id=None):
        super().__init__(message)
        self.existing_device_id = existing_device_id


class MergeNotTrackedError(DomainError):
    """设备来自缺少归属记录的旧归并，明确拒绝纠错。"""

    code = "merge_not_tracked"
    http_status = 409
