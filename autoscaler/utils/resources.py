# autoscaler/utils/resources.py

def parse_cpu(cpu_str: str) -> int:
    """
    "400m" -> 400 (mcores)
    "1"    -> 1000 (1 core)
    "1.5"  -> 1500 (1.5 core)
    """
    cpu_str = cpu_str.strip()
    if cpu_str.endswith("m"):
        return int(cpu_str[:-1])
    # в противном случае считаем значение в ядрах
    return int(float(cpu_str) * 1000)


def parse_memory(mem_str: str) -> int:
    """
    "512Mi" -> 512 (MiB)
    "2Gi"   -> 2048 (MiB)
    "1024"  -> 1024 (MiB) — если без суффикса
    """
    mem_str = mem_str.strip().lower()
    if mem_str.endswith("mi"):
        return int(mem_str[:-2])
    if mem_str.endswith("gi"):
        return int(float(mem_str[:-2]) * 1024)
    # fallback — без суффикса, считаем как MiB
    return int(float(mem_str))
