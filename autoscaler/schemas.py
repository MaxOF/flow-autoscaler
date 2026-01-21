# autoscaler/schemas.py
from typing import List, Optional
from pydantic import BaseModel, Field


class ServiceMetrics(BaseModel):
    name: str
    cpu: float = Field(..., ge=0, description="Средняя загрузка CPU, % от лимита")
    mem: float = Field(..., ge=0, description="Средняя загрузка памяти, % от лимита")
    rps: Optional[float] = Field(None, description="Средний RPS за окно")
    latency: Optional[float] = Field(None, description="Средняя/95p латентность за окно, секунды")
    cur_replicas: int = Field(..., ge=0, description="Текущее число реплик")


class NodeState(BaseModel):
    name: str
    cpu_capacity_mcores: int
    mem_capacity_mib: int
    cost_weight: float = 1.0


class ServicePlacement(BaseModel):
    node: str
    replicas: int


class ServiceDecision(BaseModel):
    service: str
    desired_replicas: int
    cpu_mcores: int = Field(..., ge=0, description="Рекомендуемый request CPU на под (mcores)")
    mem_mib: int = Field(..., ge=0, description="Рекомендуемый request памяти на под (MiB)")
    placements: List[ServicePlacement]


class OptimizeResponse(BaseModel):
    total_replicas: int
    decisions: List[ServiceDecision]
