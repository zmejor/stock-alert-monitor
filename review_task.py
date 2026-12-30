# -*- coding: utf-8 -*-
"""Windows 任务计划程序调用的收盘复盘包装脚本。

只在交易日 15:00 之后执行：
  调用 wb_review.py --push 生成并推送收盘巡检复盘；
  把输出写入 logs/review_YYYYMMDD.log，并更新 review_status.json 供状态面板显示。
"""
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import stock_alert as sa

LOG_DIR = os.path.join(HERE, "logs")
STATUS_PATH = os.path.join(HERE, "review_status.json")
def _resolve_python():
    cand = os.path.join(os.path.dirname(sys.executable), "python.exe")
    if os.path.exists(cand):
        return cand
    cand = os.path.join(HERE, "python", "python.exe")
    if os.path.exists(cand):
        return cand
    return os.path.join(
        os.environ.get("LOCALAPPDATA", ""),
        "Programs", "Python", "Python312", "python.exe",
    )


PYTHON = _resolve_python()


def write_status(**kw):
    data = {"updated_at": datetime.now().isoformat(timespec="seconds")}
    data.update(kw)
    try:
        tmp = STATUS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, STATUS_PATH)
    except OSError:
        pass


def main():
    now = datetime.now()
    dry = "--dry-run" in sys.argv
    if not dry:
        if not sa.is_trading_day(now):
            return
        hm = now.hour * 60 + now.minute
        if hm < 15 * 60:
            return

    try:
        cmd = [PYTHON, "wb_review.py"]
        if not dry:
            cmd.append("--push")
        proc = subprocess.run(
            cmd,
            cwd=HERE,
            capture_output=True,
            timeout=120,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env=dict(os.environ, PYTHONIOENCODING="utf-8"),
        )
        out = (proc.stdout or b"").decode("utf-8", "replace")
        err = (proc.stderr or b"").decode("utf-8", "replace")
        rc = proc.returncode
    except Exception as e:
        out, err, rc = "", str(e), -1

    os.makedirs(LOG_DIR, exist_ok=True)
    log_path = os.path.join(
        LOG_DIR, "review_%s.log" % now.strftime("%Y%m%d")
    )
    with open(log_path, "a", encoding="utf-8") as fp:
        fp.write("===== %s =====\n" % now.strftime("%Y-%m-%d %H:%M:%S"))
        fp.write(out)
        if err.strip():
            fp.write("\n[stderr] %s\n" % err)
        fp.write("\n[returncode] %s\n" % rc)

    pushed = "PUSH: True" in out
    ok = rc == 0 and pushed
    if dry:
        result = "演练成功（未推送）"
        ok = rc == 0
    elif "今天休市" in out:
        result = "休市（未推送）"
        ok = True
    elif ok:
        result = "推送成功"
    else:
        result = "失败，请查看日志"
    write_status(
        success=ok,
        pushed=pushed,
        result=result,
        returncode=rc,
        log_path=log_path,
    )


if __name__ == "__main__":
    main()