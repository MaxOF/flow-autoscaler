# autoscaler/prom.py
from dataclasses import dataclass
from typing import Dict, List, Optional

import os
import time

import pandas as pd
import requests

from .config import Config


@dataclass
class PrometheusSettings:
    base_url: str = os.getenv("PROM_URL", "http://localhost:9090")
    timeout: int = int(os.getenv("PROM_TIMEOUT", "20"))


class PrometheusClient:
    """
    Тонкая обёртка над HTTP API Prometheus.
    """

    def __init__(self, settings: Optional[PrometheusSettings] = None) -> None:
        if settings is None:
            settings = PrometheusSettings()
        self.settings = settings
        self.base_url = self.settings.base_url.rstrip("/")
        self.timeout = self.settings.timeout

    def _range_query(self, query: str, start: int, end: int, step_sec: int) -> list:
        """
        Выполнить range-запрос к Prometheus и вернуть raw-результат (result[]).
        """
        params = {
            "query": query,
            "start": start,
            "end": end,
            "step": f"{step_sec}s",
        }
        resp = requests.get(
            f"{self.base_url}/api/v1/query_range",
            params=params,
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "success":
            raise RuntimeError(f"Prometheus error: {data}")
        return data["data"]["result"]


def _infer_service(metric: Dict[str, str], service_names: List[str]) -> Optional[str]:
    """
    Унифицированная логика определения service:
    1) если есть label 'service' и он в списке service_names -> берём его;
    2) иначе пытаемся вывести из 'container_label_io_kubernetes_pod_name'
       по префиксу: pod начинается с '<service>-'.
    """
    raw_svc = metric.get("service")
    if raw_svc and raw_svc != "unknown" and raw_svc in service_names:
        return raw_svc

    # 2. instance: 'orders-service.default.svc.cluster.local:3002'
    instance = metric.get("instance")
    if instance:
        host = instance.split(":", 1)[0]           # 'orders-service.default.svc.cluster.local'
        base = host.split(".", 1)[0]               # 'orders-service'
        if base in service_names:
            return base

    # 3. pod_name: 'orders-service-56f9985fdd-nm8z4'
    pod_name = metric.get("container_label_io_kubernetes_pod_name") or ""
    if pod_name:
        for s in service_names:
            if pod_name == s or pod_name.startswith(s + "-"):
                return s

    # 4. container_name: 'orders' / 'payments' / 'products'
    container_name = metric.get("container_label_io_kubernetes_container_name") or ""
    if container_name:
        # строим карту base_name -> full_service_name по конфигу
        # 'orders-service' -> 'orders'
        base_map = {}
        for s in service_names:
            if s.endswith("-service"):
                base_map[s[:-len("-service")]] = s
            else:
                base_map[s] = s

        # сначала точное совпадение по base
        if container_name in base_map:
            return base_map[container_name]

        # fallback: вдруг container_name — префикс
        for base, full in base_map.items():
            if container_name.startswith(base):
                return full

    return None

def _parse_metric_timeseries(
    results: list,
    metric_name: str,
    service_names: List[str],
) -> pd.DataFrame:
    """
    Преобразует ответ Prometheus (result[]) в DataFrame:
    columns: [timestamp, service, metric_name]

    Для RPS/latency:
      - используем label 'service'.

    Для CPU/mem:
      - используем 'container_label_io_kubernetes_pod_name' и маппим по префиксу
        на конфигурируемые сервисы (orders-service, payments-service, products-service).
      - лишние сущности (например, rabbitmq, если его нет в Config.services)
        автоматически отфильтровываются.
    """
    rows = []
    for series in results:
        metric = series.get("metric", {})
        svc = _infer_service(metric, service_names)
      
        if not svc:
            continue

        for ts, val in series.get("values", []):
            try:
                v = float(val)
            except Exception:
                continue
            
            rows.append(
                {
                    "timestamp": int(float(ts)),
                    "service": svc,
                    metric_name: v,
                }
            )

    if not rows:
        return pd.DataFrame(columns=["timestamp", "service", metric_name])

    df = pd.DataFrame(rows)
    # агрегируем по времени и сервису (на случай нескольких контейнеров/роутов)
    df = (
        df.groupby(["timestamp", "service"], as_index=False)[metric_name]
        .mean()
    )
    return df


def fetch_history_for_services(
    pc: PrometheusClient,
    services_cfg: Dict[str, dict],
    history_sec: int,
    step_sec: int = 60,
) -> pd.DataFrame:
    """
    Забираем историю метрик по всем сервисам за указанное окно.

    На выходе: long-form DataFrame
      columns: [timestamp, service, cpu, mem, rps, latency]

    ВАЖНО:
    - Конфиг сервисов берётся из services_cfg / Config.services.
    - CPU и mem — в процентах от лимита (0..100+), согласно твоим PromQL.
    - RPS и latency — по сервисным метрикам requests_total_by_service /
      requests_duration_in_seconds_by_service_bucket.
    """
    cfg = Config()
    # приоритет: переданный services_cfg, иначе — из конфигурации
    if services_cfg:
        service_names = list(services_cfg.keys())
    else:
        service_names = list(cfg.services.keys())

    if not service_names:
        return pd.DataFrame(
            columns=["timestamp", "service", "cpu", "mem", "rps", "latency"]
        )

    now = int(time.time())
    start = now - history_sec

    # Твои реальные запросы, слегка адаптированы:
    # CPU и память — по pod'ам, RPS/latency — по сервисам.
    queries: Dict[str, str] = {
        "cpu": r"""
        sum(rate(container_cpu_usage_seconds_total{
            container_label_io_kubernetes_pod_name=~"orders-service-.*|payments-service-.*|products-service-.*|rabbitmq",
            container_label_io_kubernetes_container_name=~".+"
        }[1m]))
        by (container_label_io_kubernetes_container_name, container_label_io_kubernetes_pod_name)
        /
        sum(
            container_spec_cpu_quota{
                container_label_io_kubernetes_pod_name=~"orders-service-.*|payments-service-.*|products-service-.*|rabbitmq",
                container_label_io_kubernetes_container_name=~".+"
            }
            /
            container_spec_cpu_period{
                container_label_io_kubernetes_pod_name=~"orders-service-.*|payments-service-.*|rabbitmq|products-service-.*",
                container_label_io_kubernetes_container_name=~".+"
            }
        )
        by (container_label_io_kubernetes_container_name, container_label_io_kubernetes_pod_name)
        * 100
        """,
        "mem": r"""
        sum(
            container_memory_usage_bytes{
                container_label_io_kubernetes_pod_name=~"orders-service-.*|payments-service-.*|products-service-.*|rabbitmq",
                container_label_io_kubernetes_container_name=~".+"
            }
        )
        by (container_label_io_kubernetes_container_name, container_label_io_kubernetes_pod_name)
        /
        sum(
            container_spec_memory_limit_bytes{
                container_label_io_kubernetes_pod_name=~"orders-service-.*|payments-service-.*|products-service-.*|rabbitmq",
                container_label_io_kubernetes_container_name=~".+"
            } > 0
        )
        by (container_label_io_kubernetes_container_name, container_label_io_kubernetes_pod_name)
        * 100
        """,
        "rps": r"""
            sum by (instance) (rate(requests_total_by_service[1m]))
        """,
        "latency": r"""
            histogram_quantile(0.95,
        sum by (instance, route, le) (
            rate(requests_duration_in_seconds_by_service_bucket[1m])
        )
        )
        """,
    }

    frames: List[pd.DataFrame] = []

    for metric_name, query in queries.items():
        try:
            results = pc._range_query(query, start, now, step_sec)

        except Exception as exc:
            # Не валим всё приложение целиком — просто логируем и идём дальше
            print(f"[prom] query for {metric_name} failed: {exc}")
            continue

        df_m = _parse_metric_timeseries(results, metric_name, service_names)
        if not df_m.empty:
            frames.append(df_m)

    if not frames:
        # Пустой фрейм, но с нужными колонками
        return pd.DataFrame(
            columns=["timestamp", "service", "cpu", "mem", "rps", "latency"]
        )

    df = frames[0]
    for f in frames[1:]:
        df = df.merge(f, on=["timestamp", "service"], how="outer")

    df = df.sort_values("timestamp").reset_index(drop=True)
    return df


def fetch_window_for_services(
    pc: PrometheusClient,
    services_cfg: Dict[str, dict],
    window_sec: int,
    step_sec: int = 60,
) -> pd.DataFrame:
    """
    Удобная обёртка: просто забираем историю длиной window_sec.
    """
    return fetch_history_for_services(
        pc=pc,
        services_cfg=services_cfg,
        history_sec=window_sec,
        step_sec=step_sec,
    )
