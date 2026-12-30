# -*- coding: utf-8 -*-
"""每日收盘巡检复盘（供 WorkBuddy 定时任务“数字员工”调用）。

用法：
  python wb_review.py            # 只打印复盘，不推送
  python wb_review.py --push     # 打印并推送到微信（企业微信群消息推送）

逻辑：读取 config.ini 的持仓 → 拉最新行情 → 汇总涨跌与浮盈 →
      汇总当日触发过的预警（读 state.json 的 cooldown 记录）→ 推一条微信。
非交易日（行情日期不是今天）只打印“休市”，不推送。
"""
import json
import os
import subprocess
import sys
from datetime import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.stdout.reconfigure(encoding="utf-8")
import stock_alert as sa

RULE_NAMES = {
    "pct_up": "涨幅预警",
    "pct_down": "跌幅预警",
    "price_up": "上破止盈价",
    "price_down": "下破止损价",
    "fast_up": "快速拉升",
    "fast_down": "快速跳水",
    "turnover": "换手异常",
}


def monitor_alive():
    """统计正在运行的盘中监控进程数（pythonw 后台 或 启动监控.bat 起的 python 都算）。"""
    cmd = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process "
        "| Where-Object { ($_.Name -eq 'pythonw.exe' -or $_.Name -eq 'python.exe') "
        "-and $_.CommandLine -like '*stock_alert.py*' } "
        "| Measure-Object | ForEach-Object { $_.Count }",
    ]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=25)
        txt = (out.stdout or "").strip().splitlines()
        return int(txt[-1]) if txt and txt[-1].strip().isdigit() else None
    except Exception:
        return None


def main():
    push = "--push" in sys.argv
    now = datetime.now()
    if not sa.is_trading_day(now):
        print("今天休市（非交易日），不做复盘。")
        return
    cfg = sa.load_config()
    stocks = sa.load_stocks(cfg)
    codes = [s.code for s in stocks]
    quotes = sa.fetch_quotes(codes)
    today = now.strftime("%Y-%m-%d")
    today_compact = now.strftime("%Y%m%d")

    qdate = ""
    for q in quotes.values():
        ts = q.get("ts") or ""
        if len(ts) >= 8:
            qdate = ts[:8]
            break
    if qdate != today_compact:
        print("今天休市（最新行情日期：%s），不做复盘。" % (qdate or "未知"))
        return

    alive = monitor_alive()
    if alive is None:
        proc_text = "未知"
    elif alive > 0:
        proc_text = "运行中（%d 个进程）" % alive
    else:
        proc_text = "未在运行 ⚠️ 请检查"

    blocks = []
    total_mv = 0.0
    total_pnl = 0.0
    for s in stocks:
        q = quotes.get(s.code)
        if not q or q.get("price") is None:
            blocks.append("• %s（%s）行情获取失败" % (s.name or "", s.code))
            continue
        name = s.name or q.get("name") or s.code
        pct = q.get("pct") or 0.0
        lines = ["%s %s %s" % (sa.trend_icon(pct), name, s.code)]
        quote_line = "收盘 %.2f 元  %s" % (q["price"], sa.trend_badge(pct))
        lines.append(quote_line)
        extra = []
        if q.get("low") is not None and q.get("high") is not None:
            extra.append("区间 %.2f–%.2f" % (q["low"], q["high"]))
        if q.get("turnover") is not None:
            extra.append("换手 %.2f%%" % q["turnover"])
        if extra:
            lines.append("｜".join(extra))
        if s.cost and s.shares:
            pnl = (q["price"] - s.cost) * s.shares
            pnl_pct = (q["price"] - s.cost) / s.cost * 100
            total_pnl += pnl
            total_mv += q["price"] * s.shares
            lines.append("持仓 %s 股｜成本 %s｜浮盈 %s" % (
                format(int(s.shares), ","),
                sa._pretty_price(s.cost),
                sa.pnl_text(pnl, pnl_pct),
            ))
        blocks.append("\n".join(lines))

    # 当日已触发的预警（cooldown 记录）
    state = sa.load_state()
    fired = []
    for k, v in (state.get("cooldown") or {}).items():
        if not str(v).startswith(today):
            continue
        code, _, rule = k.partition(":")
        nm = next((s.name for s in stocks if s.code == code), code)
        fired.append("• %s %s（%s）" % (str(v)[11:16], nm, RULE_NAMES.get(rule, rule)))

    # 当日公告（通过 art_code 是否在 state 的基线里判断“新”）
    ann_lines = []
    seen_map = state.get("ann_seen") or {}
    for s in stocks:
        try:
            items = sa.fetch_announcements(s.code)
        except Exception:
            items = []
        known = set(seen_map.get(s.code) or [])
        for it in items[:5]:
            if it["time"].startswith(today) and it["id"] not in known:
                ann_lines.append("• %s：%s（%s）" % (s.name or s.code, it["title"], it["time"][11:16]))

    parts = [
        "🕒 %s 巡检｜盘中监控：%s" % (now.strftime("%H:%M"), proc_text),
    ]
    parts.extend(blocks)
    if total_mv:
        parts.append("💰 持仓合计：市值 %s 元，浮盈 %s 元" % (
            format(total_mv, ",.0f"), format(total_pnl, "+,.0f")))
    parts.append("🔔 今日预警：%s" % ("\n" + "\n".join(fired) if fired else "无"))
    parts.append("📢 今日新公告：%s" % ("\n" + "\n".join(ann_lines) if ann_lines else "无"))
    parts.append("─────────\n仅为行情与持仓数据整理，不构成投资建议")
    content = "\n\n".join(parts)

    print(content)
    print("-" * 40)
    if push:
        ok = sa.push_message(cfg, "📊 每日巡检复盘 · %s" % today, content)
        print("PUSH:", ok)


if __name__ == "__main__":
    main()