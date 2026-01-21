# autoscaler/api/controllers.py
import os

from fastapi import APIRouter, HTTPException, Query

from autoscaler.config import Config
from autoscaler.schemas import OptimizeResponse
from autoscaler.services.flow_service import FlowService
from autoscaler.infrastructure.k8s_actuator import K8sActuator

router = APIRouter(prefix="/flow", tags=["flow-autoscaler"])

_cfg = Config()

# Читаем настройки из окружения:
# ENABLE_K8S=false по умолчанию для локального запуска
ENABLE_K8S = os.getenv("ENABLE_K8S", "false").lower() == "true"
IN_CLUSTER = os.getenv("IN_CLUSTER", "false").lower() == "true"

_actuator = K8sActuator(
    namespace=os.getenv("K8S_NAMESPACE", "default"),
    in_cluster=IN_CLUSTER,
    enable=ENABLE_K8S,
)

_flow_service = FlowService(_cfg, _actuator)


@router.post("/optimize", response_model=OptimizeResponse)
async def optimize_flow() -> OptimizeResponse:
    """
    Только посчитать решение Flow-autoscaler (без применения к кластеру).
    Удобно для дебага/экспериментов.
    """
    try:
        return await _flow_service.optimize()
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Flow optimization failed: {e}")


@router.post("/apply", response_model=OptimizeResponse)
async def apply_flow(
    dry_run: bool = Query(
        False,
        description="Если True — отправляем patch в Kubernetes с dryRun=All (ничего реально не меняется)",
    ),
) -> OptimizeResponse:
    """
    Посчитать решение Flow-autoscaler и (опционально) применить его к Kubernetes.

    Если ENABLE_K8S=false или Kubernetes клиент не инициализирован,
    endpoint всё равно вернёт OptimizeResponse, но без реальных изменений в кластере.
    """
    try:
        return await _flow_service.apply(dry_run=dry_run)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Flow apply failed: {e}")
