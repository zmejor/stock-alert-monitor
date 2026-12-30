# -*- coding: utf-8 -*-
"""每日自动判断红框三项推送条件：上破价、下破价、换手率阈值。

规则公开、可复算：
  - 上破价 = 近 3 个已收盘交易日的最高价，相对锚定价限制在 +2% ~ +6%
  - 下破价 = 近 3 个已收盘交易日的最低价，相对锚定价限制在 -2% ~ -6%
  - 换手率阈值 = 近 5 个已收盘交易日的平均换手率 × 1.8，限制在 3% ~ 15%
锚定价优先取当前行情价，取不到时取最近一个已收盘交易日的收盘价。
只更新 price_up / price_down / turnover 三项；涨跌幅、急涨跌、冷却时间保持用户设置。
"""
import configparser
import json
import os
import re
import sys
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
import stock_alert as sa

CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")
AUTO_STATE_PATH = os.path.join(BASE_DIR, "auto_tune_state.json")

LOOKBACK_DAYS = 3
TURNOVER_LOOKBACK = 5
TURNOVER_FACTOR = 1.8
MIN_PRICE_PCT = 2.0
MAX_PRICE_PCT = 6.0
MIN_TURNOVER = 3.0
MAX_TURNOVER = 15.0
KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=%s,day,,,%d,"
QUOTE_URL = "https://qt.gtimg.cn/q=%s"


def load_config(path=None):
    path = path or CONFIG_PATH
    if not os.path.exists(path):
        raise FileNotFoundError("找不到 config.ini")
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    with open(path, "r", encoding="utf-8-sig") as fp:
        cfg.read_file(fp)
    return cfg


def load_state():
    try:
        with open(AUTO_STATE_PATH, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp = AUTO_STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(state, fp, ensure_ascii=False, indent=2)
    os.replace(tmp, AUTO_STATE_PATH)


def auto_enabled(cfg=None):
    cfg = cfg or load_config()
    return cfg.getboolean("auto_tune", "enabled", fallback=False)


def fetch_daily(code, limit=20):
    """腾讯日 K（不复权）：date/open/close/high/low/volume(手)。"""
    sym = sa.market_symbol(code)
    raw = sa.http_get(
        KLINE_URL % (sym, limit),
        referer="https://gu.qq.com/",
        timeout=10,
        retries=2,
    )
    obj = json.loads(raw.decode("utf-8"))
    node = (obj.get("data") or {}).get(sym) or {}
    rows = node.get("day") or node.get("qfqday") or []
    out = []
    for r in rows:
        if len(r) < 6:
            continue
        try:
            out.append({
                "date": str(r[0]),
                "open": float(r[1]),
                "close": float(r[2]),
                "high": float(r[3]),
                "low": float(r[4]),
                "volume": float(r[5]),
            })
        except (TypeError, ValueError):
            continue
    if not out:
        raise ValueError("历史行情为空")
    return out


def fetch_live_price_and_float_mv(code):
    """返回 (当前价, 流通市值亿)；用流通市值/现价推算流通股本，用于算历史换手。"""
    sym = sa.market_symbol(code)
    raw = sa.http_get(QUOTE_URL % sym, timeout=10, retries=2)
    text = raw.decode("gbk", errors="ignore")
    if '"' not in text:
        raise ValueError("行情返回异常")
    f = text.split('"', 2)[1].split("~")
    price = sa.to_float(f[3]) if len(f) > 3 else None
    float_mv = sa.to_float(f[44]) if len(f) > 44 else None
    return price, float_mv


def _fmt_price(v):
    return ("%.2f" % v).rstrip("0").rstrip(".") if v is not None else ""


def _fmt_turnover(v):
    return ("%.1f" % v).rstrip("0").rstrip(".") if v is not None else ""


def compute_suggestion(code, name="", now=None, rows=None,
                       current_price=None, float_mv_yi=None):
    """按最近已收盘的交易日数据，算出上破/下破/换手三项建议。"""
    now = now or datetime.now()
    today_s = now.strftime("%Y-%m-%d")
    if rows is None:
        rows = fetch_daily(code)
    completed = [r for r in rows if r["date"] < today_s]
    if len(completed) < 2:
        raise ValueError("已收盘历史行情不足 2 天")

    recent = completed[-LOOKBACK_DAYS:]
    ref_close = recent[-1]["close"]
    anchor = current_price if (current_price and current_price > 0) else ref_close
    max_pct = 4.5 if "ST" in (name or "").upper() else MAX_PRICE_PCT
    min_pct = MIN_PRICE_PCT

    up_raw = max(r["high"] for r in recent)
    down_raw = min(r["low"] for r in recent)
    up = min(max(up_raw, anchor * (1 + min_pct / 100.0)),
             anchor * (1 + max_pct / 100.0))
    down = max(min(down_raw, anchor * (1 - min_pct / 100.0)),
               anchor * (1 - max_pct / 100.0))
    price_up = round(up + 1e-9, 2)
    price_down = round(down + 1e-9, 2)
    if price_up <= price_down:
        raise ValueError("计算出的上破价不高于下破价")

    turnover = None
    avg_turnover = None
    warn = ""
    try:
        if float_mv_yi and float_mv_yi > 0:
            px = current_price if (current_price and current_price > 0) else ref_close
            float_shares = float_mv_yi * 1e8 / px
            vals = []
            for r in completed[-TURNOVER_LOOKBACK:]:
                if r.get("volume") and float_shares > 0:
                    vals.append(r["volume"] * 100.0 / float_shares * 100.0)
            if vals:
                avg_turnover = sum(vals) / len(vals)
                turnover = round(min(max(avg_turnover * TURNOVER_FACTOR, MIN_TURNOVER),
                                     MAX_TURNOVER) + 1e-9, 1)
    except Exception as e:  # 换手算不出时仍保留价格建议
        warn = "换手率建议失败：%s" % e

    return {
        "code": code,
        "name": name or code,
        "price_up": price_up,
        "price_down": price_down,
        "turnover": turnover,
        "anchor_price": round(anchor, 3),
        "ref_close": round(ref_close, 3),
        "ref_date": recent[-1]["date"],
        "lookback_days": len(recent),
        "avg_turnover": round(avg_turnover, 3) if avg_turnover is not None else None,
        "warn": warn,
    }


def suggest_for_stock(code, name="", now=None):
    rows = fetch_daily(code)
    current_price, float_mv = None, None
    try:
        current_price, float_mv = fetch_live_price_and_float_mv(code)
    except Exception:
        pass
    return compute_suggestion(
        code, name, now=now, rows=rows,
        current_price=current_price, float_mv_yi=float_mv,
    )


def _same_number(a, b, tol=1e-6):
    try:
        return abs(float(a) - float(b)) <= tol
    except (TypeError, ValueError):
        return False


def update_config_values(updates, path=None):
    """按 (section, key, value) 精确改写 config.ini，保留注释和其它内容。"""
    path = path or CONFIG_PATH
    with open(path, "r", encoding="utf-8-sig") as fp:
        lines = fp.readlines()
    current = None
    changed = set()
    new_lines = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            current = stripped[1:-1].strip()
        matched = False
        for idx, (sec, key, value) in enumerate(updates):
            if sec == current and re.match(r"^\s*%s\s*=" % re.escape(key), line):
                new_lines.append("%s = %s\n" % (key, value))
                changed.add(idx)
                matched = True
                break
        if not matched:
            new_lines.append(line)
    if len(changed) != len(updates):
        missing = [updates[i][:2] for i in range(len(updates)) if i not in changed]
        raise ValueError("找不到配置项：%s" % missing)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fp:
        fp.writelines(new_lines)
    os.replace(tmp, path)


def needs_daily_update(now=None):
    now = now or datetime.now()
    try:
        cfg = load_config()
    except Exception:
        return False
    if not cfg.getboolean("auto_tune", "enabled", fallback=False):
        return False
    return load_state().get("last_success_date") != now.strftime("%Y-%m-%d")


def apply_daily(now=None):
    """每个交易日 09:15 左右调用；同一天成功一次后不再重复改配置。"""
    now = now or datetime.now()
    today_s = now.strftime("%Y-%m-%d")
    cfg = load_config()
    if not cfg.getboolean("auto_tune", "enabled", fallback=False):
        return {"status": "disabled", "updated_at": now.isoformat(timespec="seconds")}
    state = load_state()
    if state.get("last_success_date") == today_s:
        return state

    stocks = sa.load_stocks(cfg)
    updates = []
    results = {}
    errors = {}
    for s in stocks:
        sec = "stock." + s.code
        try:
            sug = suggest_for_stock(s.code, s.name, now)
            results[s.code] = sug
            if sug.get("turnover") is None:
                errors[s.code] = sug.get("warn") or "换手率建议获取失败（保留原值）"
            # 与现有配置比较，避免无变化时改写文件触发热加载
            cur_up = sa.to_float(cfg.get(sec, "price_up", fallback=""))
            cur_down = sa.to_float(cfg.get(sec, "price_down", fallback=""))
            cur_to = sa.to_float(cfg.get(sec, "turnover", fallback=""), 0.0)
            if not _same_number(cur_up, sug["price_up"]):
                updates.append((sec, "price_up", _fmt_price(sug["price_up"])))
            if not _same_number(cur_down, sug["price_down"]):
                updates.append((sec, "price_down", _fmt_price(sug["price_down"])))
            if sug.get("turnover") is not None and not _same_number(cur_to, sug["turnover"]):
                updates.append((sec, "turnover", _fmt_turnover(sug["turnover"])))
        except Exception as e:
            errors[s.code] = str(e)

    if updates:
        update_config_values(updates)

    state = {
        "updated_at": now.isoformat(timespec="seconds"),
        "date": today_s,
        "status": "ok" if not errors else ("partial" if results else "error"),
        "stocks": results,
        "errors": errors,
        "config_changed": bool(updates),
    }
    if results and not errors:
        state["last_success_date"] = today_s
    save_state(state)
    return state


if __name__ == "__main__":
    # 手动运行：python auto_tune.py --preview 只打印；--apply 立即写配置
    now = datetime.now()
    if "--apply" in sys.argv:
        res = apply_daily(now)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        cfg = load_config()
        for s in sa.load_stocks(cfg):
            try:
                sug = suggest_for_stock(s.code, s.name, now)
                print(json.dumps(sug, ensure_ascii=False))
            except Exception as e:
                print("%s 失败：%s" % (s.code, e))