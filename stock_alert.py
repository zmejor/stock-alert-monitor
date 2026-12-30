#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
自选股盘中预警 -> 微信（PushPlus / Server酱）
零第三方依赖，Python 3.8+ 直接运行。

功能：
  1. 涨跌幅、指定价位、快速拉升/跳水、换手率异动预警；
  2. 持仓成本/数量 -> 实时浮盈浮亏；
  3. 个股最新公告提醒（东方财富公开接口）；
  4. 交易日 15:05 左右收盘汇总（可关）；
  5. 仅在 A 股交易时段请求和推送，周末/节假日通过“行情日期是否为今天”自动识别；
  6. 同一信号冷却去重，状态持久化，重启不重复轰炸。

用法：
  python stock_alert.py          # 常驻监控
  python stock_alert.py --once   # 立即跑一轮并打印结果（调试用，不依赖交易时段）
"""

import configparser
import json
import logging
import os
import sys
import time
import urllib.request
import urllib.parse
from collections import deque
from datetime import datetime

import monitor_control

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.ini")
STATE_PATH = os.path.join(BASE_DIR, "state.json")
LOG_DIR = os.path.join(BASE_DIR, "logs")
HEARTBEAT_PATH = os.path.join(BASE_DIR, "heartbeat.json")
HOLIDAYS_PATH = os.path.join(BASE_DIR, "trade_holidays.txt")
_holiday_cache = {"mtime": None, "dates": set()}

# A股连续竞价时段（本地时间）
MORNING_START, MORNING_END = 9 * 60 + 30, 11 * 60 + 30
AFTERNOON_START, AFTERNOON_END = 13 * 60, 15 * 60
# 公告检测窗口
ANN_START, ANN_END = 9 * 60 + 15, 15 * 60 + 30
# 收盘汇总窗口
SUMMARY_START, SUMMARY_END = 15 * 60, 15 * 60 + 20

QUOTE_URL = "https://qt.gtimg.cn/q=%s"
ANN_URL = (
    "https://np-anotice-stock.eastmoney.com/api/security/ann"
    "?sr=-1&page_size=5&page_index=1&ann_type=A"
    "&client_source=web&stock_list=%s"
)
PUSHPLUS_URL = "https://www.pushplus.plus/send"
SERVERCHAN_URL = "https://sctapi.ftqq.com/%s.send"
WECOM_GETTOKEN_URL = (
    "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
    "?corpid=%s&corpsecret=%s"
)
WECOM_SEND_URL = (
    "https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token=%s"
)
_wecom_token_cache = {"token": "", "expires_at": 0.0}

logger = logging.getLogger("stock-alert")
_PROCESS_START = datetime.now().isoformat(timespec="seconds")


# --------------------------------------------------------------------------- #
# 基础工具
# --------------------------------------------------------------------------- #
def setup_logging():
    os.makedirs(LOG_DIR, exist_ok=True)
    log_file = os.path.join(
        LOG_DIR, "stock_alert_%s.log" % datetime.now().strftime("%Y%m%d")
    )
    fmt = "%(asctime)s [%(levelname)s] %(message)s"
    logging.basicConfig(
        level=logging.INFO,
        format=fmt,
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


def http_get(url, referer=None, timeout=10, retries=2):
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    if referer:
        headers["Referer"] = referer
    last_err = None
    for i in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except Exception as e:  # 网络抖动时重试
            last_err = e
            time.sleep(1.5 * (i + 1))
    raise last_err


def http_post_json(url, payload, timeout=10):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def http_post_form(url, fields, timeout=10):
    data = urllib.parse.urlencode(fields).encode("utf-8")
    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def to_float(value, default=None):
    try:
        text = str(value).strip()
        if text == "" or text == "-":
            return default
        return float(text)
    except (TypeError, ValueError):
        return default


def minutes_of(now=None):
    now = now or datetime.now()
    return now.hour * 60 + now.minute


def load_holidays():
    """读取 trade_holidays.txt 中的工作日休市日期（节假日）。"""
    try:
        mtime = os.path.getmtime(HOLIDAYS_PATH)
    except OSError:
        return set()
    if _holiday_cache["mtime"] != mtime:
        dates = set()
        try:
            with open(HOLIDAYS_PATH, "r", encoding="utf-8-sig") as fp:
                for line in fp:
                    line = line.split("#", 1)[0].strip()
                    if line:
                        dates.add(line)
        except OSError:
            pass
        _holiday_cache["mtime"] = mtime
        _holiday_cache["dates"] = dates
    return _holiday_cache["dates"]


def is_trading_day(now=None):
    """是否 A 股交易日：周一至周五，且不在节假日休市表里。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    return now.strftime("%Y-%m-%d") not in load_holidays()


def market_phase(now=None):
    """给状态面板/心跳用的市场阶段文本。"""
    now = now or datetime.now()
    if not is_trading_day(now):
        return "休市"
    hm = minutes_of(now)
    if hm < MORNING_START:
        return "盘前"
    if hm <= MORNING_END:
        return "盘中"
    if hm < AFTERNOON_START:
        return "午休"
    if hm <= AFTERNOON_END:
        return "盘中"
    if hm <= SUMMARY_END:
        return "盘后"
    return "已收盘"


def write_heartbeat(phase=None, quotes=None, error=None):
    """写心跳文件，供状态面板判断监控是否活着、展示最新行情。"""
    now = datetime.now()
    data = {}
    try:
        with open(HEARTBEAT_PATH, "r", encoding="utf-8") as fp:
            data = json.load(fp)
    except (OSError, ValueError):
        data = {}
    data.update({
        "updated_at": now.isoformat(timespec="seconds"),
        "pid": os.getpid(),
        "process_started_at": _PROCESS_START,
        "phase": phase or market_phase(now),
        "trading_day": is_trading_day(now),
    })
    if quotes is not None:
        slim = {}
        for code, q in quotes.items():
            slim[code] = {
                "name": q.get("name"),
                "price": q.get("price"),
                "pct": q.get("pct"),
                "prev_close": q.get("prev_close"),
                "ts": q.get("ts"),
                "high": q.get("high"),
                "low": q.get("low"),
                "turnover": q.get("turnover"),
                "volume_ratio": q.get("volume_ratio"),
            }
        data["quotes"] = slim
    if error is not None:
        data["last_error"] = error
    elif quotes is not None:
        data["last_error"] = ""
    try:
        tmp_path = HEARTBEAT_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        os.replace(tmp_path, HEARTBEAT_PATH)
    except OSError:
        pass


def in_trading_window(now=None):
    now = now or datetime.now()
    if not is_trading_day(now):
        return False
    hm = minutes_of(now)
    return (MORNING_START <= hm <= MORNING_END) or (
        AFTERNOON_START <= hm <= AFTERNOON_END
    )


def in_ann_window(now=None):
    now = now or datetime.now()
    if not is_trading_day(now):
        return False
    return ANN_START <= minutes_of(now) <= ANN_END


def in_summary_window(now=None):
    now = now or datetime.now()
    if not is_trading_day(now):
        return False
    return SUMMARY_START <= minutes_of(now) <= SUMMARY_END


# --------------------------------------------------------------------------- #
# 配置与状态
# --------------------------------------------------------------------------- #
class StockConfig:
    def __init__(self, code):
        self.code = code
        self.name = ""
        self.cost = None
        self.shares = None
        self.alert_pct = None
        self.price_up = None
        self.price_down = None
        self.turnover = None
        self.fast_pct = None


def load_config():
    if not os.path.exists(CONFIG_PATH):
        raise FileNotFoundError("找不到 config.ini，请确认它和程序在同一个文件夹")
    cfg = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    with open(CONFIG_PATH, "r", encoding="utf-8-sig") as fp:
        cfg.read_file(fp)
    return cfg


def _cfg_float(cfg, section, key, default=None):
    if not cfg.has_option(section, key):
        return default
    return to_float(cfg.get(section, key), default)


def load_stocks(cfg):
    defaults = "alert_defaults"
    stocks = []
    for section in cfg.sections():
        if not section.lower().startswith("stock."):
            continue
        code = section.split(".", 1)[1].strip()
        if not code:
            continue
        if cfg.has_option(section, "enabled") and not cfg.getboolean(
            section, "enabled", fallback=True
        ):
            continue
        s = StockConfig(code)
        s.name = cfg.get(section, "name", fallback="").strip()
        s.cost = _cfg_float(cfg, section, "cost")
        s.shares = _cfg_float(cfg, section, "shares")
        s.alert_pct = _cfg_float(
            cfg, section, "alert_pct",
            _cfg_float(cfg, defaults, "alert_pct", 5.0),
        )
        s.price_up = _cfg_float(cfg, section, "price_up")
        s.price_down = _cfg_float(cfg, section, "price_down")
        s.turnover = _cfg_float(
            cfg, section, "turnover",
            _cfg_float(cfg, defaults, "turnover", 0.0),
        )
        s.fast_pct = _cfg_float(
            cfg, section, "fast_pct",
            _cfg_float(cfg, defaults, "fast_pct", 0.0),
        )
        stocks.append(s)
    return stocks


def load_state():
    try:
        with open(STATE_PATH, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {}


def save_state(state):
    tmp_path = STATE_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as fp:
        json.dump(state, fp, ensure_ascii=False, indent=2)
    os.replace(tmp_path, STATE_PATH)


def can_fire(state, key, cooldown_minutes):
    last = state.get("cooldown", {}).get(key)
    if not last:
        return True
    try:
        last_dt = datetime.fromisoformat(last)
    except ValueError:
        return True
    return (datetime.now() - last_dt).total_seconds() >= cooldown_minutes * 60


def mark_fired(state, keys):
    cooldown = state.setdefault("cooldown", {})
    now_iso = datetime.now().isoformat(timespec="seconds")
    for key in keys:
        cooldown[key] = now_iso


# --------------------------------------------------------------------------- #
# 行情与公告
# --------------------------------------------------------------------------- #
def market_symbol(code):
    code = code.strip()
    if code.startswith("6"):
        return "sh" + code
    if code.startswith(("4", "8", "9")):
        return "bj" + code
    return "sz" + code


def fetch_quotes(codes):
    symbols = ",".join(market_symbol(c) for c in codes)
    raw = http_get(QUOTE_URL % symbols)
    text = raw.decode("gbk", errors="ignore")
    quotes = {}
    for line in text.split(";"):
        if "=" not in line or '"' not in line:
            continue
        try:
            payload = line.split('"', 2)[1]
            f = payload.split("~")
            if len(f) < 50:
                continue
            code = f[2]
            quotes[code] = {
                "name": f[1],
                "price": to_float(f[3]),
                "prev_close": to_float(f[4]),
                "open": to_float(f[5]),
                "ts": f[30],
                "change": to_float(f[31]),
                "pct": to_float(f[32]),
                "high": to_float(f[33]),
                "low": to_float(f[34]),
                "amount_wan": to_float(f[37]),
                "turnover": to_float(f[38]),
                "volume_ratio": to_float(f[49]),
            }
        except IndexError:
            continue
    return quotes


def fetch_announcements(code):
    raw = http_get(
        ANN_URL % code,
        referer="https://data.eastmoney.com/",
    )
    obj = json.loads(raw.decode("utf-8"))
    items = (obj.get("data") or {}).get("list") or []
    result = []
    for item in items[:5]:
        art_code = item.get("art_code")
        title = item.get("title")
        if not art_code or not title:
            continue
        result.append({
            "id": art_code,
            "title": title,
            "time": (item.get("display_time") or "")[:16],
            "url": (
                "https://data.eastmoney.com/notices/detail/"
                "%s/%s.html" % (code, art_code)
            ),
        })
    return result


# --------------------------------------------------------------------------- #
# 预警评估
# --------------------------------------------------------------------------- #
def _pretty_price(value):
    text = ("%.3f" % value).rstrip("0").rstrip(".")
    return text


def trend_icon(pct):
    """A 股习惯红涨绿跌，用圆点 emoji 在纯文本里直观标出方向。"""
    if pct is None:
        return "•"
    if pct > 0:
        return "🔴"
    if pct < 0:
        return "🟢"
    return "⚪"


def trend_badge(pct):
    """涨跌幅徽章（纯文本，微信插件可正常显示）。"""
    if pct is None:
        return "-"
    if pct > 0:
        return "▲ %+.2f%%" % pct
    if pct < 0:
        return "▼ %+.2f%%" % pct
    return "0.00%"


def pnl_text(pnl, pnl_pct):
    """浮盈文本，如 “+1,234 元（+8.52%）”。"""
    return "%s 元（%+.2f%%）" % (format(pnl, "+,.0f"), pnl_pct)


def position_line(stock, price):
    if not stock.cost or not stock.shares:
        return ""
    pnl = (price - stock.cost) * stock.shares
    pnl_pct = (price - stock.cost) / stock.cost * 100 if stock.cost else 0.0
    market_value = price * stock.shares
    return (
        "\n持仓 %s 股｜成本 %s｜浮盈 %s｜市值 %s 元"
        % (
            format(int(stock.shares), ","),
            _pretty_price(stock.cost),
            pnl_text(pnl, pnl_pct),
            format(market_value, ",.0f"),
        )
    )


def quote_detail_line(q):
    parts = []
    if q.get("high") is not None and q.get("low") is not None:
        parts.append("今日区间 %.2f–%.2f" % (q["low"], q["high"]))
    if q.get("turnover") is not None:
        parts.append("换手 %.2f%%" % q["turnover"])
    if q.get("volume_ratio") is not None:
        parts.append("量比 %.2f" % q["volume_ratio"])
    if q.get("amount_wan") is not None:
        parts.append("成交额 %.2f 亿" % (q["amount_wan"] / 10000.0))
    return "｜".join(parts)


def evaluate_stock(stock, q, hist, state, cooldown_minutes, fast_minutes):
    """返回 (事件列表, 本次实际触发的冷却 key 列表)。"""
    events = []
    fired_keys = []
    price = q.get("price")
    pct = q.get("pct")
    if price is None or pct is None:
        return events, fired_keys

    name = stock.name or q.get("name") or stock.code
    head = "%s %s（%s）\n现价 %.2f 元  %s" % (
        trend_icon(pct), name, stock.code, price, trend_badge(pct)
    )
    detail = quote_detail_line(q)
    if detail:
        head += "\n\n" + detail
    pos = position_line(stock, price)
    ts_text = q.get("ts", "")
    if len(ts_text) >= 14:
        ts_text = "%s-%s-%s %s:%s" % (
            ts_text[0:4], ts_text[4:6], ts_text[6:8],
            ts_text[8:10], ts_text[10:12],
        )

    def add_event(rule_key, title, reason):
        full_key = "%s:%s" % (stock.code, rule_key)
        if not can_fire(state, full_key, cooldown_minutes):
            return
        body = "%s\n\n触发原因：%s%s\n\n时间：%s" % (
            head, reason, pos, ts_text
        )
        events.append({
            "key": full_key,
            "title": title,
            "body": body,
        })
        fired_keys.append(full_key)

    # 1. 涨跌幅阈值
    if stock.alert_pct and stock.alert_pct > 0:
        if pct >= stock.alert_pct:
            add_event(
                "pct_up",
                "【涨幅预警】%s %+.2f%%" % (name, pct),
                "涨幅达到 %.2f%%（阈值 %.2f%%）" % (pct, stock.alert_pct),
            )
        elif pct <= -stock.alert_pct:
            add_event(
                "pct_down",
                "【跌幅预警】%s %+.2f%%" % (name, pct),
                "跌幅达到 %.2f%%（阈值 -%.2f%%）" % (pct, stock.alert_pct),
            )

    # 2. 指定价位
    if stock.price_up and price >= stock.price_up:
        add_event(
            "price_up",
            "【上破价位】%s 触及 %.2f" % (name, stock.price_up),
            "现价 %.2f 已上破目标价 %.2f" % (price, stock.price_up),
        )
    if stock.price_down and price <= stock.price_down:
        add_event(
            "price_down",
            "【下破价位】%s 触及 %.2f" % (name, stock.price_down),
            "现价 %.2f 已下破止损/关注价 %.2f" % (price, stock.price_down),
        )

    # 3. 换手率异动
    if stock.turnover and stock.turnover > 0 and q.get("turnover") is not None:
        if q["turnover"] >= stock.turnover:
            add_event(
                "turnover",
                "【放量换手】%s 换手 %.2f%%" % (name, q["turnover"]),
                "换手率 %.2f%% 超过阈值 %.2f%%"
                % (q["turnover"], stock.turnover),
            )

    # 4. 短时间快速拉升 / 跳水（与 N 分钟前价格比较，跨午休不比较）
    if stock.fast_pct and stock.fast_pct > 0:
        points = hist.setdefault(stock.code, deque(maxlen=300))
        now_dt = datetime.now()
        points.append((now_dt, price))
        cutoff_seconds = (fast_minutes + 1) * 60
        base_price = None
        base_dt = None
        for dt, old_price in points:
            age = (now_dt - dt).total_seconds()
            if age >= fast_minutes * 60 and age <= cutoff_seconds:
                base_price = old_price
                base_dt = dt
                break
        if base_price and base_price > 0:
            move_pct = (price - base_price) / base_price * 100
            if move_pct >= stock.fast_pct:
                add_event(
                    "fast_up",
                    "【快速拉升】%s %+.2f%%" % (name, move_pct),
                    "约 %d 分钟内从 %.2f 拉升至 %.2f（%+.2f%%，阈值 %.2f%%）"
                    % (fast_minutes, base_price, price, move_pct,
                       stock.fast_pct),
                )
            elif move_pct <= -stock.fast_pct:
                add_event(
                    "fast_down",
                    "【快速跳水】%s %+.2f%%" % (name, move_pct),
                    "约 %d 分钟内从 %.2f 跌至 %.2f（%+.2f%%，阈值 -%.2f%%）"
                    % (fast_minutes, base_price, price, move_pct,
                       stock.fast_pct),
                )

    return events, fired_keys


# --------------------------------------------------------------------------- #
# 推送
# --------------------------------------------------------------------------- #
def _md_to_plain(text):
    """企业微信文本消息不支持 Markdown，做简单转换。"""
    import re
    lines = []
    for line in text.replace("**", "").split("\n"):
        stripped = line.strip()
        if stripped == "---":
            lines.append("----------")
            continue
        if stripped.startswith("#"):
            lines.append(stripped.lstrip("#").strip())
            continue
        if stripped.startswith("> "):
            stripped = stripped[2:].strip()
        lines.append(stripped)
    joined = "\n".join(lines)
    return re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1：\2", joined)


def wecom_send(corpid, secret, agentid, touser, title, content):
    """企业微信自建应用消息（配合“微信插件”可在个人微信里收到）。"""
    now = time.time()
    if _wecom_token_cache["expires_at"] - 60 < now:
        raw = http_get(WECOM_GETTOKEN_URL % (corpid, secret))
        token_obj = json.loads(raw.decode("utf-8"))
        if token_obj.get("errcode") != 0:
            logger.error("企业微信获取 access_token 失败：%s", token_obj)
            return False
        _wecom_token_cache["token"] = token_obj["access_token"]
        _wecom_token_cache["expires_at"] = now + int(
            token_obj.get("expires_in", 7200)
        )

    text = (title + "\n" + _md_to_plain(content)).strip()
    if len(text.encode("utf-8")) > 2000:
        text = text.encode("utf-8")[:1990].decode("utf-8", "ignore") + "…"
    payload = {
        "touser": touser or "@all",
        "msgtype": "text",
        "agentid": int(agentid),
        "text": {"content": text},
        "safe": 0,
    }
    result = http_post_json(WECOM_SEND_URL % _wecom_token_cache["token"],
                            payload)
    if result.get("errcode") == 0:
        return True
    logger.error("企业微信发送失败：%s", result)
    return False


WECOM_MD_BYTE_LIMIT = 4000


def _truncate_utf8(text, limit):
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text
    return raw[:limit - 3].decode("utf-8", "ignore") + "…"


def wecom_webhook_send(webhook_url, title, content):
    """企业微信群「消息推送」（原群机器人）Webhook 发送纯文本消息。

    注意：个人微信通过「微信插件」接收时，markdown 类型会提示“不支持此消息类型”，
    所以统一用 msgtype=text（纯文本上限 2048 字节），排版靠 emoji + 换行 + 分隔线。
    """
    body = (content or "").strip()
    text = (title + "\n" + body).strip() if body else (title or "").strip()
    text = _truncate_utf8(text, 2000)
    payload = {"msgtype": "text", "text": {"content": text}}
    result = http_post_json(webhook_url, payload)
    if result.get("errcode") == 0:
        return True
    logger.error("企业微信消息推送(webhook)发送失败：%s", result)
    return False


def _mask_url(url):
    """日志里不打印完整 webhook key。"""
    if not url:
        return ""
    if "key=" in url:
        head, key = url.split("key=", 1)
        return head + "key=" + key[:6] + "***"
    return url[:30] + "***"


def push_message(cfg, title, content):
    channel = cfg.get("push", "channel", fallback="pushplus").strip().lower()

    try:
        if channel == "wecom":
            corpid = cfg.get("push", "corpid", fallback="").strip()
            secret = cfg.get("push", "secret", fallback="").strip()
            agentid = cfg.get("push", "agentid", fallback="").strip()
            touser = cfg.get("push", "touser", fallback="@all").strip()
            if (not corpid or corpid.startswith("请替换")
                    or not secret or secret.startswith("请替换")
                    or not agentid or agentid.startswith("请替换")):
                logger.warning(
                    "未配置企业微信 corpid/agentid/secret，"
                    "以下消息仅打印到日志/控制台：\n%s\n%s",
                    title, content,
                )
                return False
            ok = wecom_send(corpid, secret, agentid, touser, title, content)
        elif channel == "wecom_robot":
            webhook_url = cfg.get("push", "webhook_url", fallback="").strip()
            if not webhook_url or webhook_url.startswith("请替换") or "key=" not in webhook_url:
                logger.warning(
                    "未配置企业微信消息推送 webhook_url，"
                    "以下消息仅打印到日志/控制台：\n%s\n%s",
                    title, content,
                )
                return False
            ok = wecom_webhook_send(webhook_url, title, content)
        else:
            token = cfg.get("push", "token", fallback="").strip()
            if not token or token.startswith("请替换"):
                logger.warning(
                    "未配置推送 token，以下消息仅打印到日志/控制台：\n%s\n%s",
                    title, content,
                )
                return False
            if channel == "serverchan":
                result = http_post_form(
                    SERVERCHAN_URL % token,
                    {"title": title, "desp": content},
                )
                ok = result.get("code") == 0
            else:
                result = http_post_json(
                    PUSHPLUS_URL,
                    {
                        "token": token,
                        "title": title,
                        "content": content,
                        "template": "markdown",
                    },
                )
                ok = result.get("code") == 200
            if not ok:
                logger.error("推送返回异常：%s", result)

        if ok:
            logger.info("推送成功：%s", title)
        return ok
    except Exception as e:
        logger.exception("推送失败：%s", e)
        return False


def merge_and_push(cfg, events):
    if not events:
        return True
    if len(events) == 1:
        title = events[0]["title"]
        content = events[0]["body"]
    else:
        title = "⚠️ 盘中预警：%d 条信号" % len(events)
        blocks = []
        for i, ev in enumerate(events, 1):
            blocks.append("【%d】%s\n%s" % (i, ev["title"], ev["body"]))
        content = "\n\n┈┈┈┈┈┈┈┈┈┈\n\n".join(blocks)
    return push_message(cfg, title, content)


# --------------------------------------------------------------------------- #
# 公告与收盘汇总
# --------------------------------------------------------------------------- #
def check_announcements(cfg, stocks, state, push=True):
    seen_map = state.setdefault("ann_seen", {})
    new_items = []
    all_ids = []

    for stock in stocks:
        try:
            items = fetch_announcements(stock.code)
        except Exception as e:
            logger.warning("获取 %s 公告失败：%s", stock.code, e)
            continue

        ids = [it["id"] for it in items]
        all_ids.extend(ids)
        seen = seen_map.setdefault(stock.code, [])

        # 首次运行只建立基线，不推送历史公告
        if not seen:
            seen_map[stock.code] = ids[:20]
            logger.info("%s 公告基线已建立（%d 条）", stock.code, len(ids))
            continue

        fresh = [it for it in items if it["id"] not in seen]
        if fresh:
            name = stock.name or stock.code
            for it in reversed(fresh):  # 按时间正序
                new_items.append((name, it))
            seen_map[stock.code] = (ids + seen)[:50]

    if new_items and push:
        lines = []
        for name, it in new_items:
            lines.append("• %s：%s\n%s" % (name, it["title"], it["url"]))
        title = "📢 公告提醒：%d 条新公告" % len(new_items)
        content = "\n\n".join(lines)
        push_message(cfg, title, content)

    return [key for key in all_ids]


def build_summary_content(today, stocks, quotes):
    """收盘汇总正文（纯文本分块排版：emoji 标涨跌 + 分隔线，微信插件可正常显示）。"""
    blocks = []
    total_mv = 0.0
    total_pnl = 0.0
    for stock in stocks:
        q = quotes.get(stock.code)
        if not q or q.get("price") is None:
            continue
        name = stock.name or q.get("name") or stock.code
        pct = q.get("pct") or 0.0
        lines = [
            "%s %s %s" % (trend_icon(pct), name, stock.code),
            "收盘 %.2f 元  %s" % (q["price"], trend_badge(pct)),
        ]
        if stock.cost and stock.shares:
            pnl = (q["price"] - stock.cost) * stock.shares
            pnl_pct = (q["price"] - stock.cost) / stock.cost * 100
            total_pnl += pnl
            total_mv += q["price"] * stock.shares
            lines.append("浮盈 %s" % pnl_text(pnl, pnl_pct))
        blocks.append("\n".join(lines))

    parts = blocks
    if total_mv:
        parts.append("💰 合计：市值 %s 元，浮盈 %s 元" % (
            format(total_mv, ",.0f"), format(total_pnl, "+,.0f")))
    parts.append("─────────\n仅为行情与持仓数据整理，不构成投资建议")
    return "\n\n".join(parts)


def push_summary(cfg, stocks, quotes, state):
    today = datetime.now().strftime("%Y-%m-%d")
    if state.get("summary_date") == today:
        return
    if not quotes:
        return
    content = build_summary_content(today, stocks, quotes)
    if push_message(cfg, "📊 收盘汇总 · %s" % today, content):
        state["summary_date"] = today
        save_state(state)


# --------------------------------------------------------------------------- #
# 主循环
# --------------------------------------------------------------------------- #
def validate_config(cfg, stocks):
    """启动时给出配置疑似错误的中文提示，不阻止运行。"""
    if not stocks:
        logger.warning("config.ini 中没有配置任何启用的 [stock.代码] 段落")
    for s in stocks:
        if (s.cost is None) != (s.shares is None):
            logger.warning(
                "%s 的 cost 和 shares 需要同时填写才会计算盈亏", s.code
            )
        if s.price_up is not None and s.price_down is not None:
            if s.price_up < s.price_down:
                logger.warning(
                    "%s 的上破价 price_up(%.2f) 低于下破价 price_down(%.2f)，"
                    "通常止盈/压力价应高于止损/支撑价，请确认是否填反",
                    s.code, s.price_up, s.price_down,
                )
        if not any([
            (s.alert_pct or 0) > 0,
            s.price_up is not None,
            s.price_down is not None,
            (s.turnover or 0) > 0,
            (s.fast_pct or 0) > 0,
        ]):
            logger.warning("%s 未开启任何价格类预警规则，仅会检查公告", s.code)


def run_one_round(cfg, state, hist, force=False,
                  do_quotes=True, do_ann=True, do_summary=True):
    stocks = load_stocks(cfg)
    if not stocks:
        return

    cooldown_minutes = cfg.getfloat(
        "monitor", "cooldown_minutes", fallback=30
    )
    fast_minutes = cfg.getint("monitor", "fast_minutes", fallback=5)

    quotes = {}
    if do_quotes:
        try:
            quotes = fetch_quotes([s.code for s in stocks])
            write_heartbeat(phase=market_phase(), quotes=quotes)
        except Exception as e:
            logger.warning("行情请求失败：%s", e)
            write_heartbeat(phase=market_phase(), error=str(e))
            return

        today_compact = datetime.now().strftime("%Y%m%d")
        events = []
        fired_keys = []

        for stock in stocks:
            q = quotes.get(stock.code)
            if not q or q.get("price") is None:
                logger.warning("未获取到 %s 的行情，检查代码是否正确",
                               stock.code)
                continue

            # 非强制模式下，行情日期不是今天说明是节假日/休市，不产生预警
            if not force and not q.get("ts", "").startswith(today_compact):
                logger.info("%s 行情日期非今天（%s），可能休市，跳过",
                            stock.code, q.get("ts", "")[:8])
                continue

            evs, keys = evaluate_stock(
                stock, q, hist, state, cooldown_minutes, fast_minutes
            )
            events.extend(evs)
            fired_keys.extend(keys)

        if events and merge_and_push(cfg, events):
            mark_fired(state, fired_keys)
            save_state(state)

    # 公告（靠已读 ID 去重；首次运行只建立基线）
    if do_ann:
        check_announcements(cfg, stocks, state, push=not force)
        save_state(state)

    # 收盘汇总（15:00 后窗口内由主循环调用，state 保证当天只推一次）
    if (do_summary and not force
            and cfg.getboolean("schedule", "summary_after_close",
                               fallback=True)
            and in_summary_window()):
        if not quotes:
            try:
                quotes = fetch_quotes([s.code for s in stocks])
            except Exception as e:
                logger.warning("收盘汇总行情请求失败：%s", e)
                return
        push_summary(cfg, stocks, quotes, state)

    if not do_quotes:
        write_heartbeat(
            phase=market_phase(),
            quotes=quotes if quotes else None,
        )


def main():
    setup_logging()
    force = "--once" in sys.argv
    cfg = load_config()
    state = load_state()
    hist = {}

    interval = cfg.getint("monitor", "interval_seconds", fallback=45)
    ann_interval = cfg.getint(
        "monitor", "announce_interval_minutes", fallback=10
    ) * 60
    try:
        cfg_mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        cfg_mtime = 0

    validate_config(cfg, load_stocks(cfg))

    if force:
        logger.info("=== 单次调试模式（--once）：忽略交易时段，公告只建基线 ===")
        run_one_round(cfg, state, hist, force=True)
        return

    # 正常启动即视为恢复监控：清掉当天“已关闭”标记，守护任务可继续拉起
    monitor_control.clear_stop_flag()
    logger.info("=== 股票预警监控已启动，轮询间隔 %s 秒 ===", interval)
    last_ann_check = 0.0
    last_wait_log = 0.0

    while True:
        try:
            # 状态面板保存 config.ini 后自动热加载，无需重启监控
            if not force:
                try:
                    mtime = os.path.getmtime(CONFIG_PATH)
                except OSError:
                    mtime = cfg_mtime
                if mtime != cfg_mtime:
                    try:
                        new_cfg = load_config()
                    except Exception as e:
                        logger.error("配置重新加载失败，继续使用旧配置：%s", e)
                        cfg_mtime = mtime
                    else:
                        cfg = new_cfg
                        cfg_mtime = mtime
                        new_interval = cfg.getint(
                            "monitor", "interval_seconds", fallback=45
                        )
                        new_interval = max(5, new_interval)
                        if new_interval != interval:
                            logger.info(
                                "配置已更新：轮询间隔 %s -> %s 秒",
                                interval, new_interval,
                            )
                        else:
                            logger.info("配置已更新：推送条件已生效")
                        interval = new_interval
                        ann_interval = cfg.getint(
                            "monitor", "announce_interval_minutes", fallback=10
                        ) * 60
                        validate_config(cfg, load_stocks(cfg))

            if not is_trading_day():
                if time.time() - last_wait_log > 600:
                    logger.info("今日休市（非交易日），等待下一个交易日……")
                    last_wait_log = time.time()
                write_heartbeat(phase="休市")
                time.sleep(30)
                continue

            if in_trading_window():
                # 连续竞价时段：行情预警每轮执行，公告按间隔执行
                ann_due = time.time() - last_ann_check >= ann_interval
                run_one_round(
                    cfg, state, hist,
                    do_quotes=True, do_ann=ann_due, do_summary=False,
                )
                if ann_due:
                    last_ann_check = time.time()
                time.sleep(interval)
            else:
                acted = False

                # 公告窗口（如盘前/午休/盘后半小时）：只查公告，不做价格预警
                if in_ann_window() and \
                        time.time() - last_ann_check >= ann_interval:
                    run_one_round(
                        cfg, state, hist,
                        do_quotes=False, do_ann=True, do_summary=False,
                    )
                    last_ann_check = time.time()
                    acted = True

                # 收盘汇总窗口：拉一次收盘行情并汇总，当天只推一次
                if in_summary_window():
                    run_one_round(
                        cfg, state, hist,
                        do_quotes=False, do_ann=False, do_summary=True,
                    )
                    acted = True

                if acted:
                    time.sleep(min(interval, 60))
                else:
                    if time.time() - last_wait_log > 600:
                        logger.info("当前非交易时段，等待开盘……")
                        last_wait_log = time.time()
                    write_heartbeat(phase=market_phase())
                    time.sleep(30)
        except KeyboardInterrupt:
            logger.info("收到退出信号，结束监控")
            break
        except Exception as e:
            logger.exception("主循环异常（将继续运行）：%s", e)
            time.sleep(30)


if __name__ == "__main__":
    main()
