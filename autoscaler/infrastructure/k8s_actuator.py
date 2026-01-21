# autoscaler/infrastructure/k8s_actuator.py

from typing import Dict, List, Optional

from kubernetes import client, config
from kubernetes.client import ApiException
from kubernetes.config.config_exception import ConfigException  # <- ВОТ ТАК
from autoscaler.schemas import ServiceDecision


class K8sActuator:
    """
    Слой применения решений Flow-autoscaler к Kubernetes.

    ВАЖНО:
    - Если не удалось инициализировать Kubernetes-клиент
      (нет in-cluster окружения, битый kubeconfig и т.п.),
      мы НЕ падаем, а переходим в no-op режим:
      apply() просто возвращает "хотим так-то", но ничего не патчит в кластере.
    """

    def __init__(
        self,
        namespace: str = "default",
        in_cluster: bool = True,
        enable: bool = True,
    ) -> None:
        self.namespace = namespace
        self.in_cluster = in_cluster
        self.enabled = enable
        self.apps_api: Optional[client.AppsV1Api] = None

        if not self.enabled:
            print("[k8s] K8sActuator disabled (enable=False). Running in no-op mode.")
            return

        try:
            if self.in_cluster:
                # Попытка загрузить конфиг из пода
                config.load_incluster_config()
            else:
                # Попытка использовать локальный kubeconfig (~/.kube/config)
                config.load_kube_config()

            self.apps_api = client.AppsV1Api()
            print("[k8s] Kubernetes client initialized successfully.")
        except (ConfigException, Exception) as e:
            # Не убиваем приложение — просто логируем и остаёмся в no-op
            print(f"[k8s] Failed to initialize Kubernetes client: {e}")
            print("[k8s] K8sActuator will work in no-op mode (no real scaling).")
            self.apps_api = None

    # autoscaler/infrastructure/k8s_actuator.py

    def apply(
        self,
        decisions: List[ServiceDecision],
        dry_run: bool = False,
    ) -> Dict[str, Dict]:
        results: Dict[str, Dict] = {}

        if not self.enabled or self.apps_api is None:
            print("[k8s] No Kubernetes client configured. apply() works in no-op mode.")
            for d in decisions:
                results[d.service] = {
                    "ok": False,
                    "replicas": d.desired_replicas,
                    "cpu_mcores": d.cpu_mcores,
                    "mem_mib": d.mem_mib,
                    "reason": "Kubernetes client not configured (no-op mode)",
                }
            return results

        for d in decisions:
            deployment_name = d.service
            replicas = d.desired_replicas
            cpu_mcores = d.cpu_mcores
            mem_mib = d.mem_mib

            # имя контейнера: 'orders-service' -> 'orders'
            base_name = deployment_name[:-len("-service")] if deployment_name.endswith("-service") else deployment_name

            # 1) Scale (как раньше)
            scale_body = client.V1Scale(
                spec=client.V1ScaleSpec(replicas=replicas)
            )

            try:
                resp_scale = self.apps_api.patch_namespaced_deployment_scale(
                    name=deployment_name,
                    namespace=self.namespace,
                    body=scale_body,
                    dry_run="All" if dry_run else None,
                )
            except ApiException as e:
                results[deployment_name] = {
                    "ok": False,
                    "replicas": replicas,
                    "cpu_mcores": cpu_mcores,
                    "mem_mib": mem_mib,
                    "status": e.status,
                    "reason": f"scale failed: {e.reason}",
                    "body": e.body,
                    "dry_run": dry_run,
                }
                continue

            # 2) Patch ресурсов Pod template (requests/limits)
            # Стратегический merge patch
            resources_patch = {
                "spec": {
                    "template": {
                        "spec": {
                            "containers": [
                                {
                                    "name": base_name,
                                    "resources": {
                                        "requests": {
                                            "cpu": f"{cpu_mcores}m",
                                            "memory": f"{mem_mib}Mi",
                                        },
                                        "limits": {
                                            "cpu": f"{cpu_mcores}m",
                                            "memory": f"{mem_mib}Mi",
                                        },
                                    },
                                }
                            ]
                        }
                    }
                }
            }

            try:
                resp_deploy = self.apps_api.patch_namespaced_deployment(
                    name=deployment_name,
                    namespace=self.namespace,
                    body=resources_patch,
                    dry_run="All" if dry_run else None,
                )

                results[deployment_name] = {
                    "ok": True,
                    "replicas": replicas,
                    "cpu_mcores": cpu_mcores,
                    "mem_mib": mem_mib,
                    "scale_api_version": resp_scale.api_version if resp_scale else None,
                    "deploy_api_version": resp_deploy.api_version if resp_deploy else None,
                    "dry_run": dry_run,
                }
            except ApiException as e:
                results[deployment_name] = {
                    "ok": False,
                    "replicas": replicas,
                    "cpu_mcores": cpu_mcores,
                    "mem_mib": mem_mib,
                    "status": e.status,
                    "reason": f"resources patch failed: {e.reason}",
                    "body": e.body,
                    "dry_run": dry_run,
                }

        return results
