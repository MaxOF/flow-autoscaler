# autoscaler/config.py
from dataclasses import dataclass, field
from typing import Dict, Any


def _default_services() -> Dict[str, Any]:
    # Базовый конфиг сервисов — можно переопределять снаружи
    return {
        "orders-service": {
            "dependencies": ["products-service", "payments-service"],
            "min_cpu": "400m",
            "max_cpu": "2000m",
            "min_memory": "512Mi",
            "max_memory": "3072Mi",
            "min_replicas": 1,
            "max_replicas": 10,
        },
        "payments-service": {
            "dependencies": [],
            "min_cpu": "400m",
            "max_cpu": "1200m",
            "min_memory": "512Mi",
            "max_memory": "2048Mi",
            "min_replicas": 1,
            "max_replicas": 10,
        },
        "products-service": {
            "dependencies": [],
            "min_cpu": "400m",
            "max_cpu": "1200m",
            "min_memory": "512Mi",
            "max_memory": "2560Mi",
            "min_replicas": 1,
            "max_replicas": 10,
        },
    }


@dataclass
class Config:
    window: int = 24              # lookback steps (T)
    horizon: int = 1              # predict t+1
    burst_lambda: float = 0.2     # threshold for burst score S_t
    burst_quantile: float = 0.95
    normal_quantile: float = 0.50
    ev_alpha: float = 0.95        # tail level for EVT
    vpa_step: float = 0.30
    cpu_headroom: float = 0.10
    mem_headroom: float = 0.10
    csv_train_path: str = 'synthetic_metrics_month.csv'

    # ВАЖНО: используем default_factory вместо голого dict
    services: Dict[str, Any] = field(default_factory=_default_services)
