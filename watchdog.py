# -*- coding: utf-8 -*-
"""盘中监控守护脚本：只在 A 股交易日的交易时段运行。

由 Windows 任务计划程序每 1 分钟触发：
  - 非交易日 / 非交易时段：直接退出，不做任何事；
  - 盘中监控在运行：只记录检查结果；
  - 盘中监控不在运行：用 pythonw.exe 静默拉起；
  - 发现多个重复实例：只保留最早的一个，结束多余的，避免重复推送。
"""
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import stock_alert as sa
import auto_tune
import housekeeping
import monitor_control

LOG_DIR = os.path.join(HERE, "logs")
STATUS_PATH = os.path.join(HERE, "watchdog_status.json")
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


def log(msg):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(
            LOG_DIR, "watchdog_%s.log" % datetime.now().strftime("%Y%m%d")
        )
        with open(path, "a", encoding="utf-8") as fp:
            fp.write("%s %s\n" % (
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg
            ))
    except OSError:
        pass


def write_status(**kw):
    data = {
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    data.update(kw)
    try:
        tmp = STATUS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, STATUS_PATH)
    except OSError:
        pass


def list_monitor_processes():
    """返回 [(pid, creation), ...]，统计 python/pythonw 跑的 stock_alert.py。"""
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
    except Exception as e:
        log("查询监控进程失败：%s" % e)
        return []


def in_watch_window(now):
    hm = now.hour * 60 + now.minute
    return (9 * 60 + 15 <= hm <= 11 * 60 + 35) or (
        12 * 60 + 55 <= hm <= 15 * 60 + 15
    )


def main():
    now = datetime.now()
    trading = sa.is_trading_day(now)
    in_window = trading and in_watch_window(now)
    # 每个交易日首次运行守护任务时顺带做一次定期清理
    if trading:
        try:
            hres = housekeeping.run_if_due(now)
            if hres.get("ran"):
                log("定期清理完成：日志-%d，配置备份-%d，过期冷却-%d" % (
                    hres.get("removed_logs", 0),
                    hres.get("removed_backups", 0),
                    hres.get("removed_cooldown", 0),
                ))
        except Exception as e:
            log("定期清理异常：%s" % e)
    if not in_window:
        write_status(
            trading_day=trading, in_window=False, action="outside",
            monitor_pids=[], last_error="",
        )
        return

    # 交易日 09:15–09:29：自动判断红框三项（上破/下破/换手），失败则下一分钟重试
    hm = now.hour * 60 + now.minute
    if 9 * 60 + 15 <= hm < 9 * 60 + 30:
        try:
            if auto_tune.needs_daily_update(now):
                res = auto_tune.apply_daily(now)
                status = res.get("status")
                if status in ("ok", "partial"):
                    log("自动判断推送条件：%s（更新 %d 只，失败 %d 只）" % (
                        status, len(res.get("stocks") or {}),
                        len(res.get("errors") or {}),
                    ))
                elif status == "error":
                    log("自动判断推送条件失败，稍后重试：%s" % res.get("errors"))
        except Exception as e:
            log("自动判断推送条件异常，稍后重试：%s" % e)

    procs = list_monitor_processes()
    pids = [p[0] for p in procs]
    action = "ok"
    error = ""

    # 今天已手动关闭或收盘自动关闭：不自动拉起，等下一个交易日 09:15 再启动
    if not procs and monitor_control.stop_flag_active(now):
        info = monitor_control.read_stop_flag()
        write_status(
            trading_day=True,
            in_window=True,
            action="stopped",
            monitor_pids=[],
            monitor_count=0,
            last_error="",
            stop_reason=info.get("reason", ""),
        )
        return

    if not procs:
        try:
            monitor_control.clear_stop_flag()
            subprocess.Popen(
                [PYTHONW, "stock_alert.py"],
                cwd=HERE,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            action = "started"
            log("未检测到盘中监控，已自动拉起")
            import time
            time.sleep(2.0)
            pids = [p[0] for p in list_monitor_processes()]
        except Exception as e:
            action = "error"
            error = str(e)
            log("自动拉起失败：%s" % e)
    elif len(procs) > 1:
        procs_sorted = sorted(procs, key=lambda x: (x[1], x[0]))
        keep = procs_sorted[0][0]
        for pid, _ in procs_sorted[1:]:
            try:
                subprocess.run(
                    ["taskkill", "/F", "/PID", str(pid)],
                    capture_output=True, timeout=10,
                )
            except Exception:
                pass
        action = "deduped"
        log("发现 %d 个监控实例，保留 PID %s，结束多余实例" % (len(procs), keep))
        pids = [keep]

    write_status(
        trading_day=True,
        in_window=True,
        action=action,
        monitor_pids=pids,
        monitor_count=len(pids),
        last_error=error,
    )


if __name__ == "__main__":
    main()