# autoscaler/services/flow_service.py

from autoscaler.config import Config
from autoscaler.core.flow_optimizer import FlowOptimizer
from autoscaler.utils.metrics import query_metrics
from autoscaler.schemas import OptimizeResponse
from autoscaler.infrastructure.k8s_actuator import K8sActuator


class FlowService:
    """
    Сервисный слой для Flow-autoscaler.
    - optimize(): только посчитать решение (без применения)
    - apply(): посчитать + применить через K8sActuator
    """

    def __init__(
        self,
        cfg: Config | None = None,
        actuator: K8sActuator | None = None,
    ):
        self._cfg = cfg or Config()
        self._optimizer = FlowOptimizer(self._cfg)
        self._actuator = actuator

    async def optimize(self) -> OptimizeResponse:
        metrics = await query_metrics(self._cfg)

        result = self._optimizer.optimize(metrics)
        return result

    async def apply(self, dry_run: bool = False) -> OptimizeResponse:
        """
        Полный цикл:
        1) забираем метрики;
        2) считаем оптимальное распределение;
        3) применяем к Kubernetes (если есть actuator);
        4) возвращаем OptimizeResponse.
        """
        metrics = await query_metrics(self._cfg)
        result = self._optimizer.optimize(metrics)

        if self._actuator is None:
            # Можно логировать warning, но падать не обязательно.
            return result

        self._actuator.apply(result.decisions, dry_run=dry_run)
        return result
