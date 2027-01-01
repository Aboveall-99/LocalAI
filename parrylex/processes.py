# ============================================================
# STAGE 4: PROCESS AND RESOURCE MANAGEMENT
# ============================================================

import re
import subprocess
from .apps import KEEP_OPEN

# Never ended by end_process: Windows itself, security, Ollama, terminals.
PROTECTED_PROCESSES = KEEP_OPEN | {
    "system", "idle", "registry", "memory compression", "secure system",
    "smss", "csrss", "wininit", "winlogon", "services", "lsass", "lsaiso",
    "svchost", "fontdrvhost", "dwm", "sihost", "msmpeng", "ollama",
    "ollama app", "llama-server",
}


def system_usage():
    """Current CPU, RAM and disk use. GPU metrics come from gpu_usage."""
    info = powershell_json(
        "[pscustomobject]@{"
        "CPU=(Get-CimInstance Win32_Processor | "
        "Measure-Object LoadPercentage -Average).Average; "
        "TotalKB=(Get-CimInstance Win32_OperatingSystem).TotalVisibleMemorySize; "
        "FreeKB=(Get-CimInstance Win32_OperatingSystem).FreePhysicalMemory}")[0]
    disks = {}
    for letter in string.ascii_uppercase:
        try:
            use = shutil.disk_usage(f"{letter}:\\")
        except OSError:
            continue
        disks[letter] = {"free_GB": round(use.free / 1024 ** 3, 1),
                         "used_percent": round(use.used * 100 / use.total)}
    return {
        "cpu_percent": info["CPU"],
        "ram_total_GB": round(info["TotalKB"] / 1024 ** 2, 1),
        "ram_used_percent": round(100 - info["FreeKB"] * 100 / info["TotalKB"]),
        "disks": disks,
    }


def top_processes(by="memory", count=5):
    """Programs using the most memory or CPU, adding up their processes."""
    rows = powershell_json(
        "Get-CimInstance Win32_PerfFormattedData_PerfProc_Process | "
        "Where-Object { $_.Name -ne '_Total' -and $_.Name -ne 'Idle' } | "
        "Select-Object Name, PercentProcessorTime, WorkingSetPrivate")
    cores = os.cpu_count() or 1
    programs = {}
    for row in rows:
        name = row["Name"].split("#")[0]
        total = programs.setdefault(name, {"name": name, "processes": 0,
                                           "ram_MB": 0, "cpu_percent": 0})
        total["processes"] += 1
        total["ram_MB"] += row["WorkingSetPrivate"] / 1024 ** 2
        total["cpu_percent"] += row["PercentProcessorTime"] / cores

    key = "cpu_percent" if str(by).lower() == "cpu" else "ram_MB"
    best = sorted(programs.values(), key=lambda p: p[key], reverse=True)
    best = best[:max(1, min(int(count), 20))]
    for program in best:
        program["ram_MB"] = round(program["ram_MB"])
        program["cpu_percent"] = round(program["cpu_percent"], 1)
    return {"sorted_by": key, "programs": best}


def gpu_usage(count=5):
    """GPU VRAM per process and, on NVIDIA cards, total memory and compute utilization."""
    rows = powershell_json(
        "Get-CimInstance Win32_PerfFormattedData_GPUPerformanceCounters_"
        "GPUProcessMemory | Select-Object Name, DedicatedUsage")
    names = {r["Id"]: r["ProcessName"] for r in powershell_json(
        "Get-Process | Select-Object Id, ProcessName")}
    used = {}
    for row in rows:
        match = re.match(r"pid_(\d+)_", row["Name"])
        if match:
            pid = int(match.group(1))
            used[pid] = used.get(pid, 0) + row["DedicatedUsage"]
    best = sorted(used.items(), key=lambda item: item[1], reverse=True)
    result = {"processes": [
        {"pid": pid, "name": names.get(pid, "unknown"),
         "vram_MB": round(size / 1024 ** 2)}
        for pid, size in best[:max(1, min(int(count), 20))] if size]}

    try:    # card totals, for NVIDIA GPUs
        done = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu",
             "--format=csv,noheader"], capture_output=True, timeout=15)
        if done.returncode == 0:
            result["nvidia_card_used_total"] = done.stdout.decode(
                errors="replace").strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return result


def find_processes(target):
    """Processes matching name or PID (partial + case-insensitive)."""
    target = str(target).strip().lower().removesuffix(".exe")
    if not target:
        return []
    rows = powershell_json(
        "Get-Process | Select-Object Id, ProcessName, WorkingSet64, CPU, Path, "
        "Responding, MainWindowTitle")
    results = []
    for r in rows:
        name = (r.get("ProcessName") or "").lower()
        title = (r.get("MainWindowTitle") or "").lower()
        pid = str(r.get("Id", ""))
        if (target == pid or
            target in name or
            target in title or
            name in target):          # also allow "nvidia" to match "NVIDIA App"
            results.append(r)
    return results


def process_details(target):
    found = find_processes(target)
    if not found:
        return {"error": f"No process matching '{target}'."}
    found.sort(key=lambda r: r.get("WorkingSet64") or 0, reverse=True)
    return {"total": len(found),
            "ram_MB": round(sum(r.get("WorkingSet64") or 0 for r in found) / 1024 ** 2),
            "processes": [{
                "pid": r["Id"], "name": r["ProcessName"],
                "ram_MB": round((r.get("WorkingSet64") or 0) / 1024 ** 2),
                "cpu_seconds": round(r.get("CPU") or 0),
                "responding": r.get("Responding"), "path": r.get("Path"),
                "title": r.get("MainWindowTitle") or "",
            } for r in found[:10]]}


def end_process(target):
    found = find_processes(target)
    if not found:
        return {"error": f"No process matching '{target}'."}
    mine = {os.getpid(), os.getppid()}
    allowed = [r for r in found if r["Id"] not in mine
               and r["ProcessName"].lower() not in PROTECTED_PROCESSES]
    if not allowed:
        return {"error": "That is a protected process and will not be ended."}

    print()
    for row in allowed:
        print(f"  {row['ProcessName']}  (PID {row['Id']})")
    print("  Unsaved work in this program will be lost.")
    if input("  Force end? [y/N]: ").strip().lower() not in ("y", "yes"):
        return DECLINED

    failed = []
    for row in allowed:
        done = subprocess.run(["taskkill", "/F", "/PID", str(int(row["Id"]))],
                              capture_output=True)
        if done.returncode != 0:
            failed.append(row["Id"])
    result = {"ended": len(allowed) - len(failed), "failed_pids": failed}
    if len(failed) == len(allowed):
        result["error"] = "Windows did not end the process."
    return result


