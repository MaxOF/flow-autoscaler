# autoscaler/utils/metrics.py
from typing import List, Dict

import numpy as np

from autoscaler.config import Config
from autoscaler.schemas import ServiceMetrics
from autoscaler.prom import PrometheusClient, fetch_window_for_services


async def query_metrics(cfg: Config) -> List[ServiceMetrics]:
    """
    Забираем метрики из Prometheus за окно длиной cfg.window * 60 секунд,
    агрегируем по сервисам и формируем ServiceMetrics.

    ВАЖНО:
    - cpu, mem — это проценты загрузки (0..100+) от лимита, как возврашает твой PromQL.
    - rps, latency — средние по окну (опционально).
    - cur_replicas пока берём из cfg.services['min_replicas'] как приближение,
      TODO: заменить на реальные данные из K8s (kube-state-metrics или Kubernetes API).
    """
    pc = PrometheusClient()

    # интерпретируем cfg.window как "количество минут" (T шагов по 60 секунд)
    window_sec = cfg.window * 60

    services_cfg: Dict[str, dict] = cfg.services or {}
    if not services_cfg:
        return []

    df = fetch_window_for_services(
        pc=pc,
        services_cfg=services_cfg,
        window_sec=window_sec,
        step_sec=60,
    )

    if df.empty:
        # Нет метрик — возвращаем, что все сервисы "молчат"
        metrics_list: List[ServiceMetrics] = []
        for name, scfg in services_cfg.items():
            cur_repl = scfg.get("min_replicas", 1)
            metrics_list.append(
                ServiceMetrics(
                    name=name,
                    cpu=0.0,
                    mem=0.0,
                    rps=0.0,
                    latency=0.0,
                    cur_replicas=cur_repl,
                )
            )
        return metrics_list

    metrics_list: List[ServiceMetrics] = []

    for name, scfg in services_cfg.items():
        df_svc = df[df["service"] == name]
    
        if df_svc.empty:
            cpu = 0.0
            mem = 0.0
            rps = 0.0
            latency = 0.0
        else:
            # Берём последние точки окна и усредняем
            # (можно заменить на quantile, если хочешь быть консервативнее)
            cpu = float(df_svc["cpu"].mean()) if "cpu" in df_svc.columns else 0.0
            mem = float(df_svc["mem"].mean()) if "mem" in df_svc.columns else 0.0

            rps = float(df_svc["rps"].mean()) if "rps" in df_svc.columns else 0.0
            latency = float(df_svc["latency"].mean()) if "latency" in df_svc.columns else 0.0

            if np.isnan(cpu):
                cpu = 0.0
            if np.isnan(mem):
                mem = 0.0
            if np.isnan(rps):
                rps = 0.0
            if np.isnan(latency):
                latency = 0.0

        # TODO: заменить на реальные данные из kube-state-metrics или AppsV1Api
        cur_repl = scfg.get("min_replicas", 1)

        metrics_list.append(
            ServiceMetrics(
                name=name,
                cpu=cpu,
                mem=mem,
                rps=rps,
                latency=latency,
                cur_replicas=cur_repl,
            )
        )

    return metrics_list
