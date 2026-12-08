"""智能客服意图分类训练系统 后端服务入口。

启动：uvicorn app.main:app --host 127.0.0.1 --port 8000
健康检查：GET /api/health
"""
from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.triage_feature import router as feature_router
from app.config import settings
from app.routers import ROUTERS
from app.routers.handover import router as handover_router
from app.store import store

app = FastAPI(title="智能客服意图分类训练系统", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/health")
def health() -> dict[str, object]:
    """健康检查：确认服务已经监听、示例数据已经就绪。"""
    return {"ok": True, "app": settings.app_name, "modules": len(store.module_names())}


@app.get("/api/overview")
def overview() -> dict[str, object]:
    """运营概览：把各业务模块的待处理量汇总成看板卡片。"""
    return store.overview()


# 交班分段领取路由含 /api/handover/... 固定前缀，必须先于通用 /api/{module}
# 动态路由注册，否则 /api/handover/scope 会被当成 module=handover 的资源查询。
app.include_router(feature_router)
app.include_router(handover_router)
for module in ROUTERS:
    app.include_router(module.router)
