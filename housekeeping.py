# -*- coding: utf-8 -*-
"""定期清理历史日志、配置备份和过期冷却记录。

默认策略：
  - 日志（stock_alert / watchdog / review）：保留最近 30 天
  - config.ini.bak-* 配置备份：保留最新 10 份
  - state.json 里的 cooldown 记录：清理超过 30 天的条目
由 watchdog.py 在每个交易日首次运行时调用一次，同一天只执行一次。
"""
import glob
import json
import os
import re
import sys
from datetime import datetime, timedelta

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOG_DIR = os.path.join(BASE_DIR, "logs")
STATE_PATH = os.path.join(BASE_DIR, "state.json")
HJ_STATE_PATH = os.path.join(BASE_DIR, "housekeeping_state.json")
CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")

LOG_RETENTION_DAYS = 30
BACKUP_KEEP = 10
COOLDOWN_RETENTION_DAYS = 30
LOG_PATTERNS = ("stock_alert_*.log", "watchdog_*.log", "review_*.log", "stop_*.log")
BACKUP_PATTERN = "config.ini.bak-*"


def _date_from_name(path):
    m = re.search(r"(20\d{6})", os.path.basename(path))
    if m:
        try:
            return datetime.strptime(m.group(1), "%Y%m%d").date()
        except ValueError:
            pass
    try:
        return datetime.fromtimestamp(os.path.getmtime(path)).date()
    except OSError:
        return None


def cleanup_logs(now=None):
    """删除超过保留天数的日志，返回删除数量。"""
    now = now or datetime.now()
    cutoff = now.date() - timedelta(days=LOG_RETENTION_DAYS)
    removed = 0
    seen = set()
    for pat in LOG_PATTERNS:
        for path in glob.glob(os.path.join(LOG_DIR, pat)):
            if path in seen or not os.path.isfile(path):
                continue
            seen.add(path)
            d = _date_from_name(path)
            if d is not None and d < cutoff:
                try:
                    os.remove(path)
                    removed += 1
                except OSError:
                    pass
    return removed


def cleanup_backups():
    """配置备份只保留最新 BACKUP_KEEP 份，返回删除数量。"""
    files = [p for p in glob.glob(os.path.join(BASE_DIR, BACKUP_PATTERN))
             if os.path.isfile(p)]
    if len(files) <= BACKUP_KEEP:
        return 0
    files.sort(key=lambda p: (os.path.getmtime(p), os.path.basename(p)),
               reverse=True)
    removed = 0
    for path in files[BACKUP_KEEP:]:
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    return removed


def cleanup_state(now=None):
    """清理 state.json 中过期的冷却记录，返回删除数量。"""
    now = now or datetime.now()
    cutoff = now.date() - timedelta(days=COOLDOWN_RETENTION_DAYS)
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fp:
            state = json.load(fp)
    except (OSError, ValueError):
        return 0
    cooldown = state.get("cooldown")
    if not isinstance(cooldown, dict) or not cooldown:
        return 0
    kept = {}
    removed = 0
    for key, val in cooldown.items():
        try:
            dt = datetime.fromisoformat(str(val))
            if dt.date() < cutoff:
                removed += 1
                continue
        except ValueError:
            pass
        kept[key] = val
    if not removed:
        return 0
    if kept:
        state["cooldown"] = kept
    else:
        state.pop("cooldown", None)
    tmp = STATE_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(state, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, STATE_PATH)
    except OSError:
        return 0
    return removed


def load_hj_state():
    try:
        with open(HJ_STATE_PATH, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {}


def save_hj_state(state):
    try:
        tmp = HJ_STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(state, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, HJ_STATE_PATH)
    except OSError:
        pass


def run_cleanup(now=None):
    now = now or datetime.now()
    res = {
        "updated_at": now.isoformat(timespec="seconds"),
        "date": now.strftime("%Y-%m-%d"),
        "removed_logs": cleanup_logs(now),
        "removed_backups": cleanup_backups(),
        "removed_cooldown": cleanup_state(now),
    }
    return res


def run_if_due(now=None):
    """同一天只执行一次；跨日后的首次调用执行清理。"""
    now = now or datetime.now()
    today = now.strftime("%Y-%m-%d")
    st = load_hj_state()
    if st.get("last_run_date") == today:
        return {"ran": False, "date": today}
    res = run_cleanup(now)
    res["ran"] = True
    st = {
        "last_run_date": today,
        "updated_at": res["updated_at"],
        "removed_logs": res["removed_logs"],
        "removed_backups": res["removed_backups"],
        "removed_cooldown": res["removed_cooldown"],
        "policy": {
            "log_retention_days": LOG_RETENTION_DAYS,
            "backup_keep": BACKUP_KEEP,
            "cooldown_retention_days": COOLDOWN_RETENTION_DAYS,
        },
    }
    save_hj_state(st)
    return res


if __name__ == "__main__":
    now = datetime.now()
    res = run_cleanup(now)
    print(json.dumps(res, ensure_ascii=False, indent=2))