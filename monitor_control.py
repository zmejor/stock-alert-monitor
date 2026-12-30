# -*- coding: utf-8 -*-
"""盘中监控进程控制：启动、停止，以及与守护脚本共享的“停止标记”。

停止标记文件 monitor_stop.json 记录当天关闭监控的原因：
  - manual：状态面板点「关闭监控」；
  - scheduled：交易日 15:35 计划任务 StockAlert-Stop 自动关闭。
守护任务 watchdog.py 看到当天有停止标记时不会把监控重新拉起；
下一个交易日 09:15 标记自动失效，监控由守护任务正常拉起。
"""
import json
import os
import subprocess
import sys
import time
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
STOP_FLAG_PATH = os.path.join(HERE, "monitor_stop.json")
LOG_DIR = os.path.join(HERE, "logs")
def _resolve_pythonw():
    cand = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if os.path.exists(cand):
        return cand
    cand = os.path.join(HERE, "python", "pythonw.exe")
    if os.path.exists(cand):
        return cand
    return os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Programs", "Python", "Python312", "pythonw.exe",
    )


PYTHONW = _resolve_pythonw()


def log_stop(msg, now=None):
    now = now or datetime.now()
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, "stop_%s.log" % now.strftime("%Y%m%d"))
        with open(path, "a", encoding="utf-8") as fp:
            fp.write("%s %s\n" % (now.strftime("%Y-%m-%d %H:%M:%S"), msg))
    except OSError:
        pass


def read_stop_flag():
    try:
        with open(STOP_FLAG_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_stop_flag(reason, pids=None, remaining=None, now=None):
    now = now or datetime.now()
    data = {
        "date": now.strftime("%Y-%m-%d"),
        "reason": reason,
        "stopped_at": now.isoformat(timespec="seconds"),
        "pids": list(pids or []),
        "remaining": list(remaining or []),
    }
    try:
        tmp = STOP_FLAG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, STOP_FLAG_PATH)
    except OSError:
        pass
    return data


def clear_stop_flag():
    try:
        if os.path.exists(STOP_FLAG_PATH):
            os.remove(STOP_FLAG_PATH)
    except OSError:
        pass


def stop_flag_active(now=None):
    now = now or datetime.now()
    info = read_stop_flag()
    return bool(info) and info.get("date") == now.strftime("%Y-%m-%d")


def list_monitor_processes():
    """返回 [(pid, creation), ...]，统计 python/pythonw 运行的 stock_alert.py。"""
    ps = (
        "Get-CimInstance Win32_Process "
        "| Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') "
        "-and $_.CommandLine -like '*stock_alert.py*' } "
        "| Select-Object ProcessId,CreationDate "
        "| ConvertTo-Json -Compress"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True, text=True, timeout=25,
        )
        txt = (out.stdout or "").strip()
        if not txt:
            return []
        obj = json.loads(txt)
        if isinstance(obj, dict):
            obj = [obj]
        rows = []
        for it in obj:
            pid = it.get("ProcessId")
            if pid:
                rows.append((int(pid), str(it.get("CreationDate") or "")))
        return rows
    except Exception:
        return []


def stop_monitor(reason="manual"):
    """结束所有盘中监控进程，并写入当天停止标记（阻止守护任务再次拉起）。"""
    now = datetime.now()
    before = list_monitor_processes()
    pids = [p[0] for p in before]
    for pid in pids:
        try:
            subprocess.run(
                ["taskkill", "/F", "/PID", str(pid)],
                capture_output=True, timeout=10,
            )
        except Exception:
            pass
    if pids:
        time.sleep(0.6)
    remaining = [p[0] for p in list_monitor_processes()]
    info = write_stop_flag(reason, pids=pids, remaining=remaining, now=now)
    label = "收盘自动关闭" if reason == "scheduled" else "手动关闭"
    if remaining:
        log_stop("%s：尝试结束 PID %s，仍有残留 PID %s" % (label, pids, remaining), now)
    elif pids:
        log_stop("%s：已结束监控 PID %s" % (label, pids), now)
    else:
        log_stop("%s：监控当时未在运行，已记录停止标记" % label, now)
    return info


def start_monitor():
    """清除停止标记并启动盘中监控（已有实例时不重复启动）。"""
    clear_stop_flag()
    if list_monitor_processes():
        return {"started": False}
    subprocess.Popen(
        [PYTHONW, "stock_alert.py"], cwd=HERE,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return {"started": True}