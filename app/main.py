"""FastAPI 应用入口与统一异常处理。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.database import Base, engine
from app.exceptions import DomainError
from app.routers import router


@asynccontextmanager
async def lifespan(app: FastAPI):
    Base.metadata.create_all(bind=engine)
    yield


app = FastAPI(
    title="设备序列号迁移与归并 API",
    version="1.0.0",
    description=(
        "处理因序列号大小写不同导致的重复登记：查重忽略大小写、"
        "并发登记串行化、运维查重号并归并、最终可启用数据库级唯一约束。"
    ),
    lifespan=lifespan,
)


@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.exception_handler(DomainError)
async def domain_error_handler(request: Request, exc: DomainError):
    payload = {"code": exc.code, "message": str(exc)}
    extra = getattr(exc, "existing_device_id", None)
    if extra is not None:
        payload["existing_device_id"] = str(extra)
    merged_into = getattr(exc, "merged_into_id", None)
    if merged_into is not None:
        payload["merged_into_id"] = str(merged_into)
    return JSONResponse(status_code=exc.http_status, content=payload)


app.include_router(router, prefix="/api/v1")
