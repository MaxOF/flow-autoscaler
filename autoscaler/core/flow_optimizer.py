# autoscaler/core/flow_optimizer.py
from typing import Dict, List

import math
import networkx as nx

from autoscaler.config import Config
from autoscaler.schemas import (
    ServiceMetrics,
    NodeState,
    ServicePlacement,
    ServiceDecision,
    OptimizeResponse,
)
from autoscaler.utils.resources import parse_cpu, parse_memory


class FlowOptimizer:
    """
    Ядро Flow-autoscaler на основе min-cost flow.
    Теперь опирается на метрики из Prometheus:
    - cpu, mem — средняя загрузка в процентах от лимита,
    - cur_replicas — текущее число реплик (пока из конфига, TODO: K8s).
    """

    def __init__(self, cfg: Config):
        self.cfg = cfg

    # ----------------- ноды -----------------

    def _build_node_states(self, services: List[ServiceMetrics]) -> List[NodeState]:
        # TODO: вынести в конфиг / отдельный провайдер нод
        return [
            NodeState(
                name="node-a",
                cpu_capacity_mcores=6000,
                mem_capacity_mib=8192,
                cost_weight=1.0,
            ),
            NodeState(
                name="node-b",
                cpu_capacity_mcores=6000,
                mem_capacity_mib=8192,
                cost_weight=1.0,
            ),
            NodeState(
                name="node-c",
                cpu_capacity_mcores=6000,
                mem_capacity_mib=8192,
                cost_weight=1.2,
            ),
        ]

    def _estimate_node_capacity_in_pods(
        self,
        node: NodeState,
        svc_confs: Dict[str, Dict],
    ) -> int:
        if not svc_confs:
            return 0

        min_cpus = []
        min_mems = []
        for conf in svc_confs.values():
            min_cpus.append(parse_cpu(conf["min_cpu"]))
            min_mems.append(parse_memory(conf["min_memory"]))

        avg_cpu = sum(min_cpus) / len(min_cpus)
        avg_mem = sum(min_mems) / len(min_mems)

        by_cpu = node.cpu_capacity_mcores // avg_cpu
        by_mem = node.mem_capacity_mib // avg_mem

        capacity = int(min(by_cpu, by_mem))
        return max(capacity, 0)

    # ----------------- desired replicas -----------------

    def _compute_desired_replicas(
        self,
        metrics: ServiceMetrics,
        svc_conf: Dict,
        max_scale_step: int = 5,
    ) -> int:
        """
        HPA-подобная логика:
        - metrics.cpu, metrics.mem — средняя загрузка (% от лимита)
        - target_cpu_util = 1 - cpu_headroom  (например, 0.9 == 90%)
        - target_mem_util = 1 - mem_headroom

        desired_replicas_cpu = cur * cpu_pct / target_cpu_pct
        desired_replicas_mem = cur * mem_pct / target_mem_pct
        """

        min_replicas = svc_conf.get("min_replicas", 1)
        max_replicas = svc_conf.get("max_replicas", 10)

        cur = metrics.cur_replicas
        if cur <= 0:
            # если сервис в нуле, считаем базовый минимум
            cur = min_replicas or 1

        cpu_pct = metrics.cpu or 0.0   # 0..100+
        mem_pct = metrics.mem or 0.0   # 0..100+

        target_cpu_pct = (1.0 - self.cfg.cpu_headroom) * 100.0  # напр. 90%
        target_mem_pct = (1.0 - self.cfg.mem_headroom) * 100.0  # напр. 90%

        # если метрика отсутствует/нулевая — не масштабируем по ней
        if cpu_pct > 0 and target_cpu_pct > 0:
            replicas_cpu = math.ceil(cur * cpu_pct / target_cpu_pct)
        else:
            replicas_cpu = cur

        if mem_pct > 0 and target_mem_pct > 0:
            replicas_mem = math.ceil(cur * mem_pct / target_mem_pct)
        else:
            replicas_mem = cur

        desired = max(replicas_cpu, replicas_mem, min_replicas)
        desired = min(desired, max_replicas)

        # ограничиваем скорость изменения (анти-flapping)
        lower = max(cur - max_scale_step, min_replicas)
        upper = min(cur + max_scale_step, max_replicas)
        desired = min(max(desired, lower), upper)

        if desired == 0 and min_replicas > 0:
            desired = min_replicas

        return desired

    # ----------------- основной метод -----------------

    def optimize(self, metrics: List[ServiceMetrics]) -> OptimizeResponse:
        svc_confs: Dict[str, Dict] = {
            name: conf for name, conf in self.cfg.services.items()
        }
        metrics = [m for m in metrics if m.name in svc_confs]

        if not metrics:
            return OptimizeResponse(total_replicas=0, decisions=[])

        # 1) считаем желаемые реплики + ресурсы
        svc_replicas: Dict[str, int] = {}
        svc_resources: Dict[str, tuple[int, int]] = {}  # name -> (cpu_mcores, mem_mib)
        total_replicas = 0

        for m in metrics:
            conf = svc_confs[m.name]
            r = self._compute_desired_replicas(m, conf)
            cpu_req, mem_req = self._compute_resources(m, conf)

            svc_replicas[m.name] = r
            svc_resources[m.name] = (cpu_req, mem_req)
            total_replicas += r

        if total_replicas == 0:
            return OptimizeResponse(total_replicas=0, decisions=[])

        # 2) ноды (как было)
        nodes: List[NodeState] = self._build_node_states(metrics)

        node_capacities: Dict[str, int] = {}
        total_node_capacity = 0
        for n in nodes:
            cap = self._estimate_node_capacity_in_pods(n, svc_confs)
            node_capacities[n.name] = cap
            total_node_capacity += cap

        if total_node_capacity < total_replicas:
            raise ValueError(
                f"Недостаточно емкости нод: нужно {total_replicas} реплик, "
                f"а вмещается только {total_node_capacity}."
            )

        # 3) граф min-cost flow (как было)
        G = nx.DiGraph()
        source = "src"
        sink = "snk"

        G.add_node(source, demand=-total_replicas)
        G.add_node(sink, demand=total_replicas)

        for m in metrics:
            svc_node = f"svc:{m.name}"
            G.add_node(svc_node, demand=0)
            replicas = svc_replicas[m.name]
            G.add_edge(source, svc_node, capacity=replicas, weight=0)

        for m in metrics:
            svc_node = f"svc:{m.name}"
            replicas = svc_replicas[m.name]
            for n in nodes:
                node_node = f"node:{n.name}"
                if node_node not in G:
                    G.add_node(node_node, demand=0)

                G.add_edge(
                    svc_node,
                    node_node,
                    capacity=replicas,
                    weight=int(n.cost_weight * 100),
                )

        for n in nodes:
            node_node = f"node:{n.name}"
            cap = node_capacities[n.name]
            G.add_edge(node_node, sink, capacity=cap, weight=0)

        # 4) решаем min-cost flow
        flow = nx.min_cost_flow(G)

        # 5) парсим результат + ресурсы
        decisions: List[ServiceDecision] = []

        for m in metrics:
            svc_name = m.name
            svc_node = f"svc:{svc_name}"
            svc_flow = flow.get(svc_node, {})

            placements: List[ServicePlacement] = []
            total_assigned = 0
            replicas_needed = svc_replicas[svc_name]
            cpu_req, mem_req = svc_resources[svc_name]

            for n in nodes:
                node_node = f"node:{n.name}"
                r = svc_flow.get(node_node, 0)
                if r > 0:
                    placements.append(ServicePlacement(node=n.name, replicas=r))
                    total_assigned += r

            if total_assigned < replicas_needed and placements:
                deficit = replicas_needed - total_assigned
                placements[0].replicas += deficit

            decisions.append(
                ServiceDecision(
                    service=svc_name,
                    desired_replicas=replicas_needed,
                    cpu_mcores=cpu_req,
                    mem_mib=mem_req,
                    placements=placements,
                )
            )

        return OptimizeResponse(
            total_replicas=total_replicas,
            decisions=decisions,
        )

    
    # autoscaler/core/flow_optimizer.py

    def _compute_resources(
        self,
        metrics: ServiceMetrics,
        svc_conf: Dict,
    ) -> tuple[int, int]:
        """
        Рекомендуемые CPU/Memory requests на ПОД
        (в mcores и MiB) в стиле VPA-light.

        Используем:
        - min_cpu, max_cpu, min_memory, max_memory из конфига как границы,
        - cfg.vpa_step как относительный шаг изменения (например, 0.15 => ±15%),
        - cpu/mem (% от лимита) как сигнал "много / мало".
        """

        min_cpu = parse_cpu(svc_conf["min_cpu"])
        max_cpu = parse_cpu(svc_conf["max_cpu"])
        min_mem = parse_memory(svc_conf["min_memory"])
        max_mem = parse_memory(svc_conf["max_memory"])

        # БАЗА: берём минимум как текущий request, пока не подтянем реальные значения из K8s
        # TODO: заменить на реальные requests из Deployment (через Kubernetes API)
        cur_cpu_req = min_cpu
        cur_mem_req = min_mem
    
        cpu_pct = metrics.cpu or 0.0
        mem_pct = metrics.mem or 0.0
    
        target_cpu_pct = (1.0 - self.cfg.cpu_headroom) * 100.0  # например, 90%
        target_mem_pct = (1.0 - self.cfg.mem_headroom) * 100.0
   
        step = self.cfg.vpa_step  # относительный шаг, например 0.15 (15%)

        # --- CPU ---
        new_cpu_req = cur_cpu_req
        if cpu_pct > 0 and target_cpu_pct > 0:
            if cpu_pct > target_cpu_pct * 1.05:
                # Явно не хватает CPU — увеличиваем request
                new_cpu_req = int(cur_cpu_req * (1.0 + step))
            elif cpu_pct < target_cpu_pct * 0.7:
                # Заметно недогружены — можно уменьшить
                new_cpu_req = int(cur_cpu_req * (1.0 - step))

        new_cpu_req = max(min_cpu, min(max_cpu, new_cpu_req))

        # --- Memory ---
        new_mem_req = cur_mem_req
        if mem_pct > 0 and target_mem_pct > 0:
            if mem_pct > target_mem_pct * 1.05:
                new_mem_req = int(cur_mem_req * (1.0 + step))
            elif mem_pct < target_mem_pct * 0.7:
                new_mem_req = int(cur_mem_req * (1.0 - step))

        new_mem_req = max(min_mem, min(max_mem, new_mem_req))
        print(new_cpu_req)
        return new_cpu_req, new_mem_req

