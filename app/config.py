"""运行参数，全部通过环境变量覆盖。"""
import os

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://app:app@localhost:5432/snm",
)

# 序列号只允许英文字母和数字，长度上限
SERIAL_MAX_LENGTH = 128

# 归并重号清理完成后启用的数据库级唯一索引名
UNIQUE_INDEX_NAME = "ux_devices_serial_norm_active"
