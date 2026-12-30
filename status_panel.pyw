# -*- coding: utf-8 -*-
"""股票预警 · 可视化运行状态面板（双击 打开状态面板.bat 即可打开）。

每 2 秒自动刷新：盘中监控是否运行、心跳、持仓浮盈、自动守护与收盘复盘状态、最近日志。
"""
import configparser
import ctypes
import json
import os
import re
import subprocess
import sys
import tkinter as tk
from datetime import datetime
from tkinter import messagebox

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import stock_alert as sa
import auto_tune
import monitor_control

HEARTBEAT = os.path.join(HERE, "heartbeat.json")
WATCHDOG_STATUS = os.path.join(HERE, "watchdog_status.json")
REVIEW_STATUS = os.path.join(HERE, "review_status.json")
AUTO_TUNE_STATUS = os.path.join(HERE, "auto_tune_state.json")
CONFIG = os.path.join(HERE, "config.ini")
LOG_DIR = os.path.join(HERE, "logs")

BG = "#F4F6F9"
CARD = "#FFFFFF"
TEXT = "#1F2937"
MUTED = "#6B7280"
GREEN = "#188038"
RED = "#D93025"
ORANGE = "#E37400"
BLUE = "#1A73E8"


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fp:
            return json.load(fp)
    except (OSError, ValueError):
        return {}


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not h:
        return False
    try:
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    finally:
        ctypes.windll.kernel32.CloseHandle(h)


def parse_dt(text):
    try:
        return datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None


def age_text(dt):
    sec = max(0, int((datetime.now() - dt).total_seconds()))
    if sec < 60:
        return "%d 秒前" % sec
    if sec < 3600:
        return "%d 分钟前" % (sec // 60)
    return "%d 小时前" % (sec // 3600)


def load_stocks():
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    try:
        with open(CONFIG, "r", encoding="utf-8-sig") as fp:
            cp.read_file(fp)
    except OSError:
        return []
    rows = []
    for sec in cp.sections():
        if not sec.lower().startswith("stock."):
            continue
        code = sec.split(".", 1)[1].strip()
        if cp.has_option(sec, "enabled") and not cp.getboolean(sec, "enabled", fallback=True):
            continue
        cost = cp.get(sec, "cost", fallback="").strip()
        shares = cp.get(sec, "shares", fallback="").strip()
        rows.append({
            "code": code,
            "name": cp.get(sec, "name", fallback=code).strip() or code,
            "cost": sa.to_float(cost),
            "shares": sa.to_float(shares),
        })
    return rows


def latest_log_tail(n=6):
    try:
        files = [
            os.path.join(LOG_DIR, f) for f in os.listdir(LOG_DIR)
            if f.startswith("stock_alert_") and f.endswith(".log")
        ]
        if not files:
            return "（暂无日志）"
        files.sort(key=os.path.getmtime, reverse=True)
        with open(files[0], "r", encoding="utf-8", errors="ignore") as fp:
            lines = fp.read().splitlines()
        return "\n".join(lines[-n:]) if lines else "（日志为空）"
    except OSError as e:
        return "读取日志失败：%s" % e


def update_config_file(updates):
    """按 (section, key, value) 精确改写 config.ini，保留注释和其它内容。"""
    with open(CONFIG, "r", encoding="utf-8-sig") as fp:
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
            if sec == current and re.match(
                r"^\s*%s\s*=" % re.escape(key), line
            ):
                new_lines.append("%s = %s\n" % (key, value))
                changed.add(idx)
                matched = True
                break
        if not matched:
            new_lines.append(line)
    if len(changed) != len(updates):
        missing = [updates[i][:2] for i in range(len(updates)) if i not in changed]
        raise ValueError("找不到配置项：%s" % missing)
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fp:
        fp.writelines(new_lines)
    os.replace(tmp, CONFIG)


def fmt_num(text):
    text = str(text).strip()
    try:
        v = float(text)
        if v == int(v):
            return str(int(v))
        return ("%.4f" % v).rstrip("0").rstrip(".")
    except (TypeError, ValueError):
        return text


def format_shares(value):
    if value is None:
        return "--"
    v = float(value)
    if v == int(v):
        return format(int(v), ",")
    return fmt_num(v)


def parse_holding_inputs(shares_raw, cost_raw):
    """返回 (shares, cost)；都留空返回 (None, None)，只填一项报错。"""
    shares_raw = str(shares_raw).strip().replace(",", "")
    cost_raw = str(cost_raw).strip().replace(",", "")
    if not shares_raw and not cost_raw:
        return None, None
    if not shares_raw or not cost_raw:
        raise ValueError("持仓股数和成本价请同时填写（仅观察可都留空）")
    try:
        shares = float(shares_raw)
    except ValueError:
        raise ValueError("持仓股数必须是数字")
    if shares <= 0:
        raise ValueError("持仓股数必须大于 0")
    try:
        cost = float(cost_raw)
    except ValueError:
        raise ValueError("成本价必须是数字")
    if cost <= 0:
        raise ValueError("成本价必须大于 0")
    return shares, cost


def backup_config():
    try:
        if os.path.exists(CONFIG):
            dest = "%s.bak-%s" % (CONFIG, datetime.now().strftime("%Y%m%d-%H%M%S"))
            if not os.path.exists(dest):
                import shutil
                shutil.copy2(CONFIG, dest)
    except OSError:
        pass


def read_config():
    cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
    with open(CONFIG, "r", encoding="utf-8-sig") as fp:
        cp.read_file(fp)
    return cp


def normalize_webhook_url(text):
    """从粘贴内容里提取并清理企业微信群机器人 Webhook 地址。"""
    text = str(text or "").strip().strip('"').strip("'")
    m = re.search(r"https?://[^\s\"'<>，。；;]+", text)
    if m:
        text = m.group(0)
    return text.rstrip("，。；;、)")


def push_config_status(cp=None):
    """返回 (是否已配置, 说明)。未配置或还是占位符时返回 False。"""
    if cp is None:
        try:
            cp = read_config()
        except OSError:
            return False, "未找到 config.ini"
    channel = cp.get("push", "channel", fallback="wecom_robot").strip().lower()
    if channel == "wecom_robot":
        url = cp.get("push", "webhook_url", fallback="").strip()
        if (not url or url.startswith("请替换") or "key=" not in url
                or not url.lower().startswith("http")):
            return False, "企业微信群机器人 Webhook 尚未配置"
        return True, ""
    if channel == "wecom":
        for key in ("corpid", "agentid", "secret"):
            val = cp.get("push", key, fallback="").strip()
            if not val or val.startswith("请替换"):
                return False, "企业微信自建应用 %s 尚未配置" % key
        return True, ""
    token = cp.get("push", "token", fallback="").strip()
    if not token or token.startswith("请替换"):
        return False, "%s Token 尚未配置" % (
            "Server酱" if channel == "serverchan" else "PushPlus")
    return True, ""


def list_stock_sections():
    """返回配置里所有 [stock.代码]（含 enabled=false 的）。"""
    try:
        cp = read_config()
    except OSError:
        return []
    rows = []
    for sec in cp.sections():
        if not sec.lower().startswith("stock."):
            continue
        code = sec.split(".", 1)[1].strip()
        try:
            enabled = cp.getboolean(sec, "enabled", fallback=True)
        except ValueError:
            enabled = True
        rows.append({
            "section": sec,
            "code": code,
            "name": cp.get(sec, "name", fallback=code).strip() or code,
            "cost": sa.to_float(cp.get(sec, "cost", fallback="")),
            "shares": sa.to_float(cp.get(sec, "shares", fallback="")),
            "enabled": enabled,
        })
    return rows


def append_stock_section(code, name, shares, cost):
    """向 config.ini 末尾追加一只新股票，并尽量补上自动判断的三项阈值。"""
    cp = read_config()
    sec = "stock." + code
    if any(s.lower() == sec.lower() for s in cp.sections()):
        raise ValueError("股票 %s 已经存在" % code)
    alert = cp.get("alert_defaults", "alert_pct", fallback="5.0").strip() or "5.0"
    try:
        if float(alert) <= 0:
            alert = "5.0"
    except ValueError:
        alert = "5.0"
    up, down, turnover = "", "", "0"
    auto_on = cp.getboolean("auto_tune", "enabled", fallback=False)
    if auto_on:
        try:
            sug = auto_tune.suggest_for_stock(code, name)
            up = auto_tune._fmt_price(sug["price_up"])
            down = auto_tune._fmt_price(sug["price_down"])
            if sug.get("turnover") is not None:
                turnover = auto_tune._fmt_turnover(sug["turnover"])
        except Exception:
            pass
    block = [
        "\n[stock.%s]\n" % code,
        "name = %s\n" % name,
        "cost = %s\n" % (fmt_num(cost) if cost is not None else ""),
        "shares = %s\n" % (fmt_num(shares) if shares is not None else ""),
        "alert_pct = %s\n" % alert,
        "price_up = %s\n" % up,
        "price_down = %s\n" % down,
        "turnover = %s\n" % turnover,
        "fast_pct = 2.0\n",
        "enabled = true\n",
    ]
    backup_config()
    try:
        with open(CONFIG, "r", encoding="utf-8-sig") as fp:
            old = fp.read()
    except OSError:
        old = ""
    if old and not old.endswith("\n"):
        old += "\n"
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fp:
        fp.write(old + "".join(block))
    os.replace(tmp, CONFIG)


def remove_stock_section(code):
    """从 config.ini 删除整段 [stock.代码]，返回是否删除。"""
    target = ("stock." + code).lower()
    with open(CONFIG, "r", encoding="utf-8-sig") as fp:
        lines = fp.readlines()
    start = None
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if s[1:-1].strip().lower() == target:
                start = i
                break
    if start is None:
        return False
    end = len(lines)
    for j in range(start + 1, len(lines)):
        s = lines[j].strip()
        if s.startswith("[") and s.endswith("]"):
            end = j
            break
    # 连同段前紧邻的一个空行一起删掉
    if start > 0 and lines[start - 1].strip() == "":
        start -= 1
    new_lines = lines[:start] + lines[end:]
    backup_config()
    tmp = CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="") as fp:
        fp.writelines(new_lines)
    os.replace(tmp, CONFIG)
    return True


def bind_mousewheel(widget, canvas):
    def _wheel(event):
        canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
    widget.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", _wheel))
    widget.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))


class Panel:
    def __init__(self, root):
        self.root = root
        root.title("股票预警 · 运行状态面板")
        root.geometry("620x680")
        root.minsize(580, 620)
        root.configure(bg=BG)
        self.font_title = ("Microsoft YaHei UI", 14, "bold")
        self.font_big = ("Microsoft YaHei UI", 16, "bold")
        self.font = ("Microsoft YaHei UI", 10)
        self.font_bold = ("Microsoft YaHei UI", 10, "bold")
        self.font_small = ("Microsoft YaHei UI", 9)
        self.font_mono = ("Consolas", 9)
        self.build()
        self.refresh()
        self.root.after(500, self.maybe_open_push_setup)
        self.root.after(2000, self.loop)

    def card(self, parent, **kw):
        return tk.Frame(
            parent, bg=CARD, highlightbackground="#E5E7EB",
            highlightthickness=1, **kw
        )

    def build(self):
        wrap = tk.Frame(self.root, bg=BG)
        wrap.pack(fill="both", expand=True, padx=12, pady=8)

        # 标题
        head = tk.Frame(wrap, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="📈 股票预警 · 运行状态", font=self.font_title,
                 bg=BG, fg=TEXT).pack(side="left")
        self.clock = tk.Label(head, text="", font=self.font_small, bg=BG, fg=MUTED)
        self.clock.pack(side="right")
        tk.Button(
            head, text="推送接口配置", font=self.font_small,
            command=lambda: self.open_push_setup(False), relief="flat",
            bg="#E8F0FE", fg=BLUE, padx=8, pady=2, cursor="hand2",
        ).pack(side="right", padx=(0, 10))

        # 主状态卡
        st = self.card(wrap)
        st.pack(fill="x", pady=(6, 6))
        row = tk.Frame(st, bg=CARD)
        row.pack(fill="x", padx=14, pady=8)
        self.dot = tk.Label(row, text="●", font=("Microsoft YaHei UI", 24),
                            bg=CARD, fg=MUTED)
        self.dot.pack(side="left", padx=(0, 8))
        txt = tk.Frame(row, bg=CARD)
        txt.pack(side="left", fill="x", expand=True)
        self.status_main = tk.Label(txt, text="检查中…", font=self.font_big,
                                    bg=CARD, fg=TEXT, anchor="w")
        self.status_main.pack(fill="x")
        self.status_sub = tk.Label(txt, text="", font=self.font_small,
                                   bg=CARD, fg=MUTED, anchor="w", justify="left")
        self.status_sub.pack(fill="x", pady=(2, 0))

        # 市场与心跳卡
        info = self.card(wrap)
        info.pack(fill="x", pady=(0, 6))
        self.market_line = tk.Label(info, text="", font=self.font,
                                    bg=CARD, fg=TEXT, anchor="w")
        self.market_line.pack(fill="x", padx=14, pady=(6, 2))
        self.heartbeat_line = tk.Label(info, text="", font=self.font_small,
                                       bg=CARD, fg=MUTED, anchor="w")
        self.heartbeat_line.pack(fill="x", padx=14, pady=(0, 2))
        self.rules_line = tk.Label(info, text="", font=self.font_small,
                                   bg=CARD, fg=TEXT, anchor="w", justify="left")
        self.rules_line.pack(fill="x", padx=14, pady=(0, 6))

        # 持仓卡
        pos = self.card(wrap)
        pos.pack(fill="x", pady=(0, 6))
        pos_head = tk.Frame(pos, bg=CARD)
        pos_head.pack(fill="x", padx=14, pady=(6, 2))
        tk.Label(pos_head, text="持仓行情", font=self.font_bold, bg=CARD, fg=TEXT,
                 anchor="w").pack(side="left")
        self.pnl_total_label = tk.Label(pos_head, text="", font=self.font_small,
                                        bg=CARD, fg=TEXT, anchor="e")
        self.pnl_total_label.pack(side="right")
        rows_wrap = tk.Frame(pos, bg=CARD)
        rows_wrap.pack(fill="x", padx=14, pady=(0, 6))
        self.rows_canvas = tk.Canvas(rows_wrap, bg=CARD, highlightthickness=0, height=66)
        self.rows_canvas.pack(side="left", fill="x", expand=True)
        self.rows_scroll = tk.Scrollbar(rows_wrap, orient="vertical",
                                        command=self.rows_canvas.yview)
        self.rows_canvas.configure(yscrollcommand=self.rows_scroll.set)
        self.rows_frame = tk.Frame(self.rows_canvas, bg=CARD)
        self.rows_window = self.rows_canvas.create_window(
            (0, 0), window=self.rows_frame, anchor="nw")
        self.rows_frame.bind(
            "<Configure>",
            lambda e: self.rows_canvas.configure(scrollregion=self.rows_canvas.bbox("all")),
        )
        self.rows_canvas.bind(
            "<Configure>",
            lambda e: self.rows_canvas.itemconfigure(self.rows_window, width=e.width),
        )
        bind_mousewheel(self.rows_canvas, self.rows_canvas)

        # 定时任务卡
        sch = self.card(wrap)
        sch.pack(fill="x", pady=(0, 6))
        tk.Label(sch, text="自动任务", font=self.font_bold, bg=CARD, fg=TEXT,
                 anchor="w").pack(fill="x", padx=14, pady=(6, 2))
        self.watchdog_line = tk.Label(sch, text="", font=self.font_small,
                                      bg=CARD, fg=TEXT, anchor="w", justify="left")
        self.watchdog_line.pack(fill="x", padx=14, pady=(0, 2))
        self.review_line = tk.Label(sch, text="", font=self.font_small,
                                    bg=CARD, fg=TEXT, anchor="w", justify="left")
        self.review_line.pack(fill="x", padx=14, pady=(0, 2))
        self.plan_line = tk.Label(sch, text="", font=self.font_small,
                                  bg=CARD, fg=MUTED, anchor="w", justify="left",
                                  wraplength=565)
        self.plan_line.pack(fill="x", padx=14, pady=(0, 6))

        # 按钮固定在底部（先于日志区域 pack，避免窗口较矮时被挤出屏幕）
        btns = tk.Frame(wrap, bg=BG)
        btns.pack(side="bottom", fill="x", pady=(2, 0))
        tk.Button(btns, text="立即刷新", font=self.font, command=self.refresh,
                  relief="flat", bg="#E8F0FE", fg=BLUE, padx=10, pady=5).pack(side="left")
        tk.Button(btns, text="启动监控", font=self.font,
                  command=self.start_monitor, relief="flat",
                  bg="#E6F4EA", fg=GREEN, padx=10, pady=5).pack(side="left", padx=5)
        tk.Button(btns, text="关闭监控", font=self.font,
                  command=self.stop_monitor, relief="flat",
                  bg="#FCE8E6", fg=RED, padx=10, pady=5).pack(side="left", padx=5)
        tk.Button(btns, text="持仓管理", font=self.font,
                  command=self.open_holdings, relief="flat",
                  bg="#F3E8FD", fg="#7B1FA2", padx=10, pady=5).pack(side="left", padx=5)
        tk.Button(btns, text="推送条件设置", font=self.font,
                  command=self.open_settings, relief="flat",
                  bg="#FEF7E0", fg="#B06000", padx=10, pady=5).pack(side="left", padx=5)
        tk.Button(btns, text="打开日志", font=self.font,
                  command=self.open_logs, relief="flat",
                  bg="#F1F3F4", fg=TEXT, padx=10, pady=5).pack(side="right")

        # 日志卡（占用剩余高度）
        lg = self.card(wrap)
        lg.pack(fill="both", expand=True, pady=(0, 0))
        tk.Label(lg, text="最近日志", font=self.font_bold, bg=CARD, fg=TEXT,
                 anchor="w").pack(fill="x", padx=14, pady=(6, 2))
        self.log_box = tk.Text(lg, height=3, font=self.font_mono, bg="#F9FAFB",
                               fg="#374151", relief="flat", wrap="word")
        self.log_box.pack(fill="both", expand=True, padx=14, pady=(0, 6))

    def start_monitor(self):
        try:
            monitor_control.start_monitor()
        except Exception as e:
            messagebox.showerror("启动失败", str(e), parent=self.root)
        self.root.after(500, self.refresh)

    def stop_monitor(self):
        if not monitor_control.list_monitor_processes():
            messagebox.showinfo("关闭监控", "盘中监控当前未在运行。", parent=self.root)
            self.refresh()
            return
        if not messagebox.askyesno(
            "关闭监控",
            "确定关闭盘中监控吗？\n\n关闭后今天自动守护不会再拉起；\n"
            "下一个交易日 09:15 会自动启动，也可点「启动监控」立即恢复。",
            parent=self.root,
        ):
            return
        info = monitor_control.stop_monitor("manual")
        if info.get("remaining"):
            messagebox.showwarning(
                "关闭监控",
                "部分进程未能结束：%s" % info.get("remaining"),
                parent=self.root,
            )
        self.root.after(500, self.refresh)

    def open_logs(self):
        try:
            os.startfile(LOG_DIR)
        except OSError:
            pass

    def open_holdings(self):
        if getattr(self, "holdings_win", None) and self.holdings_win.winfo_exists():
            self.holdings_win.lift()
            self.holdings_win.focus_force()
            self._holdings_rebuild_rows()
            return
        win = tk.Toplevel(self.root)
        self.holdings_win = win
        win.title("持仓与股票管理")
        win.geometry("680x600")
        win.minsize(620, 520)
        win.configure(bg=BG)
        win.transient(self.root)

        tk.Label(
            win, text="持仓与股票管理（保存后监控自动热加载，无需重启）",
            font=self.font_title, bg=BG, fg=TEXT,
        ).pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(
            win, text="添加股票：代码 6 位；名称留空会自动获取；仅观察可把股数/成本都留空。",
            font=self.font_small, bg=BG, fg=MUTED,
        ).pack(anchor="w", padx=16, pady=(0, 8))

        add_box = tk.LabelFrame(
            win, text=" 添加股票 ", font=self.font_bold,
            bg=CARD, fg=TEXT, padx=6, pady=6,
        )
        add_box.pack(fill="x", padx=16, pady=(0, 8))
        add_defs = [
            ("代码（6位）", 8), ("名称（可选）", 12),
            ("持仓股数", 9), ("成本价", 8),
        ]
        add_entries = []
        for col, (lab, width) in enumerate(add_defs):
            tk.Label(add_box, text=lab, font=self.font_small, bg=CARD,
                     fg=MUTED, anchor="w").grid(
                row=0, column=col, sticky="ews", padx=5, pady=(2, 1))
            ent = tk.Entry(add_box, font=self.font, width=width)
            ent.grid(row=1, column=col, sticky="ew", padx=5, pady=(0, 2))
            add_box.grid_columnconfigure(col, weight=1)
            add_entries.append(ent)
        tk.Label(add_box, text=" ", font=self.font_small, bg=CARD).grid(
            row=0, column=4, sticky="w")
        tk.Button(
            add_box, text="添加股票", font=self.font_bold,
            command=lambda: self.add_stock_from_form(
                add_entries, win),
            relief="flat", bg="#E6F4EA", fg=GREEN, padx=12, pady=5,
        ).grid(row=1, column=4, sticky="ew", padx=(8, 4), pady=(0, 2))
        add_box.grid_columnconfigure(4, weight=0)

        tip = tk.Label(
            win,
            text="修改某只股票的股数/成本后点该行「保存」；「移除」会删除该股全部配置（修改前自动备份 config.ini）。\n"
                 "新增股票默认涨跌幅±5%、急涨跌±2%；自动判断开启时会立即尝试填入上破/下破/换手。",
            font=self.font_small, bg=BG, fg=MUTED, justify="left",
        )
        tip.pack(side="bottom", anchor="w", padx=16, pady=(0, 8))

        list_box = tk.LabelFrame(
            win, text=" 现有股票 ", font=self.font_bold,
            bg=CARD, fg=TEXT, padx=4, pady=4,
        )
        list_box.pack(fill="both", expand=True, padx=16, pady=(0, 6))
        holder = tk.Frame(list_box, bg=CARD)
        holder.pack(fill="both", expand=True, padx=2, pady=2)
        canvas = tk.Canvas(holder, bg=CARD, highlightthickness=0, height=240)
        scroll = tk.Scrollbar(holder, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        inner = tk.Frame(canvas, bg=CARD)
        wid = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(wid, width=e.width),
        )
        bind_mousewheel(canvas, canvas)

        self._holdings_inner = inner
        self._holdings_canvas = canvas
        self._holdings_rebuild_rows()

    def _holdings_rebuild_rows(self):
        inner = getattr(self, "_holdings_inner", None)
        if inner is None or not inner.winfo_exists():
            return
        for ch in inner.winfo_children():
            ch.destroy()
        for col in range(7):
            inner.grid_columnconfigure(col, weight=0)
        inner.grid_columnconfigure(1, weight=1)
        headers = ["股票", "名称", "持仓股数", "成本价", "启用", "", ""]
        for col, text in enumerate(headers):
            tk.Label(inner, text=text, font=self.font_small, bg=CARD,
                     fg=MUTED, anchor="w").grid(
                row=0, column=col, sticky="w", padx=5, pady=(2, 4))
        rows = list_stock_sections()
        if not rows:
            tk.Label(
                inner, text="还没有股票，请在上方添加（例如 600000）。",
                font=self.font, bg=CARD, fg=MUTED, anchor="w",
            ).grid(row=1, column=0, columnspan=7, sticky="w", padx=6, pady=12)
        for r, item in enumerate(rows, start=1):
            disabled = not item["enabled"]
            fg = MUTED if disabled else TEXT
            tk.Label(
                inner, text="%s\n%s" % (item["name"], item["code"]),
                font=self.font_small, bg=CARD, fg=fg,
                anchor="w", justify="left",
            ).grid(row=r, column=0, sticky="w", padx=5, pady=4)
            name_ent = tk.Entry(inner, font=self.font_small, width=9)
            name_ent.insert(0, item["name"])
            name_ent.grid(row=r, column=1, sticky="ew", padx=4, pady=4)
            shares_ent = tk.Entry(inner, font=self.font_small, width=8)
            shares_ent.insert(0, "" if item["shares"] is None else fmt_num(item["shares"]))
            shares_ent.grid(row=r, column=2, sticky="ew", padx=4, pady=4)
            cost_ent = tk.Entry(inner, font=self.font_small, width=7)
            cost_ent.insert(0, "" if item["cost"] is None else fmt_num(item["cost"]))
            cost_ent.grid(row=r, column=3, sticky="ew", padx=4, pady=4)
            en_var = tk.BooleanVar(value=item["enabled"])
            tk.Checkbutton(
                inner, variable=en_var, bg=CARD, activebackground=CARD,
            ).grid(row=r, column=4, sticky="w", padx=4, pady=4)
            tk.Button(
                inner, text="保存", font=self.font_small,
                command=lambda it=item, ne=name_ent, se=shares_ent,
                ce=cost_ent, ev=en_var: self.save_holding_row(
                    it, ne.get(), se.get(), ce.get(), ev.get()),
                relief="flat", bg="#E6F4EA", fg=GREEN, padx=6, pady=2,
            ).grid(row=r, column=5, sticky="ew", padx=3, pady=4)
            tk.Button(
                inner, text="移除", font=self.font_small,
                command=lambda it=item: self.remove_holding_row(it),
                relief="flat", bg="#FCE8E6", fg=RED, padx=6, pady=2,
            ).grid(row=r, column=6, sticky="ew", padx=(3, 5), pady=4)
        inner.update_idletasks()
        canvas = getattr(self, "_holdings_canvas", None)
        if canvas is not None and canvas.winfo_exists():
            canvas.configure(scrollregion=canvas.bbox("all"))

    def add_stock_from_form(self, entries, win):
        code = entries[0].get().strip()
        name = entries[1].get().strip()
        shares_raw = entries[2].get().strip()
        cost_raw = entries[3].get().strip()
        if not re.match(r"^\d{6}$", code):
            messagebox.showerror("填写有误", "股票代码必须是 6 位数字", parent=win)
            return
        if any(s["code"] == code for s in list_stock_sections()):
            messagebox.showerror("股票已存在", "股票 %s 已经在配置里了，请在下方列表修改。" % code, parent=win)
            return
        try:
            shares, cost = parse_holding_inputs(shares_raw, cost_raw)
        except ValueError as e:
            messagebox.showerror("填写有误", str(e), parent=win)
            return
        win.config(cursor="watch")
        win.update_idletasks()
        try:
            if not name:
                try:
                    quotes = sa.fetch_quotes([code])
                    name = ((quotes.get(code) or {}).get("name") or "").strip()
                except Exception:
                    name = ""
                if not name:
                    if not messagebox.askyesno(
                        "未获取到名称",
                        "没有获取到 %s 的行情名称，可能代码不存在或网络异常。\n仍要添加吗？将暂用代码作为名称。" % code,
                        parent=win,
                    ):
                        return
                    name = code
            append_stock_section(code, name, shares, cost)
        except Exception as e:
            messagebox.showerror("添加失败", str(e), parent=win)
            return
        finally:
            win.config(cursor="")
        for ent in entries:
            ent.delete(0, "end")
        self.refresh()
        self._holdings_rebuild_rows()
        hold_txt = (
            "持仓 %s 股，成本 %s 元" % (format_shares(shares), fmt_num(cost))
            if shares is not None else "暂未填写持仓"
        )
        messagebox.showinfo(
            "已添加",
            "已添加 %s（%s）：%s。\n监控会在下一轮自动热加载，新股票会显示在持仓列表。" % (
                name, code, hold_txt),
            parent=win,
        )

    def save_holding_row(self, item, name_raw, shares_raw, cost_raw, enabled):
        name = name_raw.strip() or item["code"]
        try:
            shares, cost = parse_holding_inputs(shares_raw, cost_raw)
        except ValueError as e:
            messagebox.showerror("填写有误", str(e), parent=self.holdings_win)
            return
        updates = [
            (item["section"], "name", name),
            (item["section"], "cost", fmt_num(cost) if cost is not None else ""),
            (item["section"], "shares", fmt_num(shares) if shares is not None else ""),
            (item["section"], "enabled", "true" if enabled else "false"),
        ]
        try:
            update_config_file(updates)
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self.holdings_win)
            return
        self.refresh()
        self._holdings_rebuild_rows()
        messagebox.showinfo(
            "已保存",
            "已更新 %s（%s）。" % (name, item["code"]),
            parent=self.holdings_win,
        )

    def remove_holding_row(self, item):
        if not messagebox.askyesno(
            "确认移除",
            "确定移除 %s（%s）吗？\n会删除该股票的全部持仓和推送条件配置（修改前会自动备份 config.ini）。" % (
                item["name"], item["code"]),
            parent=self.holdings_win,
        ):
            return
        try:
            remove_stock_section(item["code"])
        except Exception as e:
            messagebox.showerror("移除失败", str(e), parent=self.holdings_win)
            return
        self.refresh()
        self._holdings_rebuild_rows()

    def maybe_open_push_setup(self):
        """首次使用（未配置推送接口）时自动弹出配置窗口。"""
        if getattr(self, "_push_prompt_checked", False):
            return
        self._push_prompt_checked = True
        ok, _ = push_config_status()
        if not ok:
            self.open_push_setup(True)

    def open_push_setup(self, first_run=False):
        """推送接口配置窗口：粘贴自己的 Webhook / Token，可直接保存并发测试。"""
        if getattr(self, "push_win", None) and self.push_win.winfo_exists():
            self.push_win.lift()
            self.push_win.focus_force()
            return
        try:
            cp = read_config()
        except Exception:
            cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
        parent_win = self.root
        if getattr(self, "settings_win", None) and self.settings_win.winfo_exists():
            parent_win = self.settings_win
        win = tk.Toplevel(self.root)
        self.push_win = win
        win.title("推送接口配置（每个使用者需自己配置）")
        win.geometry("680x620")
        win.minsize(640, 580)
        win.configure(bg=BG)
        win.transient(parent_win)

        btns = tk.Frame(win, bg=BG)
        btns.pack(side="bottom", fill="x", padx=16, pady=(6, 10))

        title = "首次使用 · 配置推送接口" if first_run else "推送接口配置"
        tk.Label(win, text=title, font=self.font_title, bg=BG, fg=TEXT).pack(
            anchor="w", padx=16, pady=(14, 2))
        guide = (
            "每个使用者都要配置自己的推送接口，不能共用。个人微信接收设置步骤：\n"
            "1) 企业微信建内部群 → 右上角 … → 消息推送 → 添加 → 新建，复制这个群的 Webhook 地址；\n"
            "2) 打开企业微信管理后台「我的企业 → 微信插件」，用个人微信扫码关注，并保持微信「设置 → 接收企业消息」开启；\n"
            "3) 把 Webhook 地址粘贴到下方，点「保存并发送测试」，个人微信收到测试消息即配置成功。"
        )
        tk.Label(win, text=guide, font=self.font_small, bg=BG, fg=MUTED,
                 justify="left", wraplength=640).pack(anchor="w", padx=16, pady=(0, 8))

        ch_var = tk.StringVar(
            value=(cp.get("push", "channel", fallback="wecom_robot").strip().lower()
                   or "wecom_robot")
        )
        ch_bar = tk.Frame(win, bg=BG)
        ch_bar.pack(fill="x", padx=16, pady=(0, 6))
        for val, label in (
            ("wecom_robot", "企业微信群消息推送+微信插件（推荐）"),
            ("pushplus", "PushPlus"),
            ("serverchan", "Server酱"),
            ("wecom", "企业微信自建应用"),
        ):
            tk.Radiobutton(
                ch_bar, text=label, variable=ch_var, value=val,
                font=self.font_small, bg=BG, activebackground=BG, fg=TEXT,
            ).pack(side="left", padx=(0, 8))

        fields = tk.Frame(win, bg=CARD, highlightbackground="#E5E7EB",
                          highlightthickness=1)
        fields.pack(fill="both", expand=True, padx=16, pady=(0, 8))
        frames = {}

        def clean_current(val):
            val = str(val or "").strip()
            return "" if val.startswith("请替换") else val

        def set_entry(ent, val):
            ent.delete(0, "end")
            ent.insert(0, val)

        def paste_entry(ent):
            try:
                txt = win.clipboard_get()
            except Exception:
                txt = ""
            if txt:
                set_entry(ent, txt.strip())

        # --- 企业微信群机器人 ---
        f_robot = tk.Frame(fields, bg=CARD)
        tk.Label(
            f_robot, text="粘贴企业微信群机器人 Webhook 地址（整段粘贴即可，带多余文字会自动识别）：",
            font=self.font_small, bg=CARD, fg=TEXT, anchor="w",
        ).pack(fill="x", padx=12, pady=(10, 4))
        webhook_text = tk.Text(f_robot, height=5, font=self.font, wrap="word",
                               relief="solid", bd=1)
        webhook_text.pack(fill="x", padx=12, pady=(0, 4))
        webhook_text.insert("1.0", clean_current(cp.get("push", "webhook_url", fallback="")))
        robot_bar = tk.Frame(f_robot, bg=CARD)
        robot_bar.pack(fill="x", padx=12, pady=(0, 8))
        def paste_robot():
            try:
                txt = win.clipboard_get()
            except Exception:
                txt = ""
            if txt:
                url = normalize_webhook_url(txt)
                webhook_text.delete("1.0", "end")
                webhook_text.insert("1.0", url or txt.strip())
        tk.Button(
            robot_bar, text="📋 从剪贴板粘贴", font=self.font_small,
            command=paste_robot, relief="flat", bg="#E8F0FE", fg=BLUE,
            padx=10, pady=3,
        ).pack(side="left")
        tk.Label(
            robot_bar, text="每个群/每个使用者使用自己的 Webhook，不要共用",
            font=self.font_small, bg=CARD, fg=MUTED,
        ).pack(side="left", padx=10)
        frames["wecom_robot"] = f_robot

        # --- PushPlus / Server酱 Token ---
        f_pp = tk.Frame(fields, bg=CARD)
        tk.Label(
            f_pp, text="PushPlus：https://www.pushplus.plus/ → 微信登录 → 一对一推送 → 复制 token，粘贴到下面：",
            font=self.font_small, bg=CARD, fg=TEXT, anchor="w",
        ).pack(fill="x", padx=12, pady=(12, 4))
        pp_row = tk.Frame(f_pp, bg=CARD)
        pp_row.pack(fill="x", padx=12, pady=(0, 8))
        ent_pp = tk.Entry(pp_row, font=self.font, width=50)
        ent_pp.pack(side="left", fill="x", expand=True)
        ent_pp.insert(0, clean_current(cp.get("push", "token", fallback="")))
        tk.Button(
            pp_row, text="粘贴", font=self.font_small,
            command=lambda: paste_entry(ent_pp),
            relief="flat", bg="#E8F0FE", fg=BLUE, padx=10, pady=3,
        ).pack(side="left", padx=(8, 0))
        frames["pushplus"] = f_pp

        f_sc = tk.Frame(fields, bg=CARD)
        tk.Label(
            f_sc, text="Server酱：https://sct.ftqq.com/ → 微信登录 → 复制 SendKey（SCT 开头），粘贴到下面：",
            font=self.font_small, bg=CARD, fg=TEXT, anchor="w",
        ).pack(fill="x", padx=12, pady=(12, 4))
        sc_row = tk.Frame(f_sc, bg=CARD)
        sc_row.pack(fill="x", padx=12, pady=(0, 8))
        ent_sc = tk.Entry(sc_row, font=self.font, width=50)
        ent_sc.pack(side="left", fill="x", expand=True)
        ent_sc.insert(0, clean_current(cp.get("push", "token", fallback="")))
        tk.Button(
            sc_row, text="粘贴", font=self.font_small,
            command=lambda: paste_entry(ent_sc),
            relief="flat", bg="#E8F0FE", fg=BLUE, padx=10, pady=3,
        ).pack(side="left", padx=(8, 0))
        frames["serverchan"] = f_sc

        # --- 企业微信自建应用 ---
        f_wecom = tk.Frame(fields, bg=CARD)
        wecom_defs = [
            ("企业ID（corpid）", "corpid", 42),
            ("AgentId", "agentid", 18),
            ("Secret", "secret", 42),
            ("接收人（@all 或账号，多个用 | 分隔）", "touser", 42),
        ]
        wecom_entries = {}
        for row_i, (lab, key, width) in enumerate(wecom_defs):
            tk.Label(f_wecom, text=lab, font=self.font_small, bg=CARD, fg=MUTED,
                     anchor="w").grid(row=row_i, column=0, sticky="w", padx=12, pady=(8 if row_i == 0 else 3, 1))
            ent = tk.Entry(f_wecom, font=self.font, width=width, show=("*" if key == "secret" else ""))
            ent.grid(row=row_i, column=1, sticky="ew", padx=12, pady=(8 if row_i == 0 else 3, 1))
            val = clean_current(cp.get("push", key, fallback=""))
            if key == "touser" and not val:
                val = "@all"
            ent.insert(0, val)
            wecom_entries[key] = ent
        f_wecom.grid_columnconfigure(1, weight=1)
        frames["wecom"] = f_wecom

        def show_channel():
            for fr in frames.values():
                fr.pack_forget()
            frames.get(ch_var.get(), f_robot).pack(fill="both", expand=True)

        def do_save(send_test_after):
            ch = ch_var.get()
            try:
                updates = [("push", "channel", ch)]
                if ch == "wecom_robot":
                    url = normalize_webhook_url(webhook_text.get("1.0", "end"))
                    if (not url or not url.lower().startswith("https://")
                            or "key=" not in url):
                        raise ValueError(
                            "请粘贴完整的 Webhook 地址（应以 https:// 开头并包含 key=）")
                    updates.append(("push", "webhook_url", url))
                elif ch == "wecom":
                    vals = {k: e.get().strip() for k, e in wecom_entries.items()}
                    if not vals["corpid"] or not vals["agentid"] or not vals["secret"]:
                        raise ValueError("企业ID、AgentId、Secret 都必须填写")
                    for k in ("corpid", "agentid", "secret", "touser"):
                        updates.append(("push", k, vals[k] or "@all"))
                else:
                    ent = ent_pp if ch == "pushplus" else ent_sc
                    token = ent.get().strip()
                    if not token:
                        raise ValueError("请粘贴 Token")
                    if any(c.isspace() for c in token):
                        raise ValueError("Token 中间不能有空格或换行")
                    updates.append(("push", "token", token))
                backup_config()
                update_config_file(updates)
            except ValueError as e:
                messagebox.showerror("请检查", str(e), parent=win)
                return
            except Exception as e:
                messagebox.showerror("保存失败", str(e), parent=win)
                return
            self.refresh()
            if not send_test_after:
                messagebox.showinfo(
                    "已保存", "推送接口已保存，监控会在下一轮自动热加载。", parent=win)
                win.destroy()
                return
            win.config(cursor="watch")
            win.update_idletasks()
            ok = False
            try:
                cfg = sa.load_config()
                ok = sa.push_message(
                    cfg,
                    "🧪 推送测试 · %s" % datetime.now().strftime("%H:%M"),
                    "这是一条测试消息：股票预警推送通道正常。",
                )
            except Exception:
                ok = False
            finally:
                win.config(cursor="")
            if ok:
                messagebox.showinfo(
                    "测试成功",
                    "已保存并发送测试消息，请查看个人微信是否收到。\n"
                    "若未收到：确认个人微信已扫码关注自己的企业微信「微信插件」，"
                    "并在微信里开启接收企业消息。",
                    parent=win,
                )
                win.destroy()
                self.refresh()
            else:
                messagebox.showwarning(
                    "已保存，但测试发送失败",
                    "配置已保存，但测试消息发送失败。\n"
                    "请检查粘贴的 Webhook/Token 是否完整；详细返回见 logs 文件夹。",
                    parent=win,
                )

        show_channel()
        tk.Button(
            btns, text="保存并发送测试", font=self.font_bold,
            command=lambda: do_save(True), relief="flat",
            bg="#E6F4EA", fg=GREEN, padx=16, pady=7,
        ).pack(side="left")
        tk.Button(
            btns, text="仅保存", font=self.font,
            command=lambda: do_save(False), relief="flat",
            bg="#E8F0FE", fg=BLUE, padx=14, pady=7,
        ).pack(side="left", padx=10)
        tk.Button(
            btns, text=("稍后再说" if first_run else "关闭"), font=self.font,
            command=win.destroy, relief="flat",
            bg="#F1F3F4", fg=TEXT, padx=14, pady=7,
        ).pack(side="right")

    def open_settings(self):
        if getattr(self, "settings_win", None) and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
        try:
            with open(CONFIG, "r", encoding="utf-8-sig") as fp:
                cp.read_file(fp)
        except OSError as e:
            messagebox.showerror("读取配置失败", str(e))
            return

        win = tk.Toplevel(self.root)
        self.settings_win = win
        win.title("推送条件设置")
        win.geometry("700x660")
        win.configure(bg=BG)
        win.transient(self.root)
        self.set_entries = []

        tk.Label(
            win, text="推送条件设置（保存后监控自动热加载，无需重启）",
            font=self.font_title, bg=BG, fg=TEXT,
        ).pack(anchor="w", padx=16, pady=(14, 2))
        tk.Label(
            win, text="留空或填 0 表示关闭该项；涨跌幅按当日涨跌幅判断，急涨急跌按窗口内涨跌幅判断。",
            font=self.font_small, bg=BG, fg=MUTED,
        ).pack(anchor="w", padx=16, pady=(0, 4))

        auto_bar = tk.Frame(win, bg=BG)
        auto_bar.pack(fill="x", padx=16, pady=(0, 8))
        self.auto_var = tk.BooleanVar(
            value=cp.getboolean("auto_tune", "enabled", fallback=False)
        )
        tk.Checkbutton(
            auto_bar, text="每个交易日 09:15 自动判断红框三项",
            variable=self.auto_var, font=self.font_small, bg=BG, fg=TEXT,
            activebackground=BG,
        ).pack(side="left")
        tk.Button(
            auto_bar, text="自动判断推荐值", font=self.font_small,
            command=self.fill_auto_values, relief="flat",
            bg="#E8F0FE", fg=BLUE, padx=10, pady=3,
        ).pack(side="right")
        self._stock_meta = []

        def add_field(parent, row, col, label, section, key, value,
                      kind="float", blank=False, lo=None, hi=None):
            tk.Label(parent, text=label, font=self.font_small, bg=CARD,
                     fg=MUTED, anchor="w").grid(
                row=row, column=col, sticky="ew", padx=6, pady=(6, 1))
            ent = tk.Entry(parent, font=self.font, width=9)
            ent.insert(0, "" if value is None else str(value))
            ent.grid(row=row + 1, column=col, sticky="ew", padx=6, pady=(0, 4))
            parent.grid_columnconfigure(col, weight=1)
            self.set_entries.append({
                "section": section, "key": key, "entry": ent,
                "kind": kind, "blank": blank, "lo": lo, "hi": hi,
                "label": label,
            })

        # 底部按钮先 pack，保证股票数量增加时也不会被挤出窗口
        btns = tk.Frame(win, bg=BG)
        btns.pack(side="bottom", fill="x", padx=16, pady=(6, 10))
        tk.Button(
            btns, text="保存并生效", font=self.font_bold, command=self.save_settings,
            relief="flat", bg="#E6F4EA", fg=GREEN, padx=18, pady=7,
        ).pack(side="left")
        tk.Button(
            btns, text="取消", font=self.font, command=win.destroy,
            relief="flat", bg="#F1F3F4", fg=TEXT, padx=18, pady=7,
        ).pack(side="left", padx=10)
        tk.Button(
            btns, text="推送接口配置", font=self.font,
            command=lambda: self.open_push_setup(False), relief="flat",
            bg="#F3E8FD", fg="#7B1FA2", padx=12, pady=7,
        ).pack(side="right", padx=(0, 8))
        tk.Button(
            btns, text="发送测试消息", font=self.font, command=self.send_test,
            relief="flat", bg="#E8F0FE", fg=BLUE, padx=14, pady=7,
        ).pack(side="right")

        tip = tk.Label(
            win,
            text="自动判断：上破=近3日最高、下破=近3日最低（距现价2%~6%），换手=近5日均换手×1.8（3%~15%）；\n轮询建议 5–15 秒；冷却 30 分钟表示同类信号 30 分钟内不重复推。",
            font=self.font_small, bg=BG, fg=MUTED, justify="left",
        )
        tip.pack(side="bottom", anchor="w", padx=16, pady=(0, 4))

        gbox = tk.LabelFrame(
            win, text=" 通用设置 ", font=self.font_bold,
            bg=CARD, fg=TEXT, padx=4, pady=2,
        )
        gbox.pack(side="bottom", fill="x", padx=16, pady=(0, 6))
        gdefs = [
            ("快速波动窗口（分钟）", "fast_minutes", "int", 1, 60),
            ("同一信号冷却（分钟）", "cooldown_minutes", "int", 0, 1440),
            ("行情轮询间隔（秒）", "interval_seconds", "int", 5, 300),
        ]
        for col, (lab, key, kind, lo, hi) in enumerate(gdefs):
            val = cp.get("monitor", key, fallback="").strip()
            add_field(gbox, 0, col, lab, "monitor", key, val, kind, False, lo, hi)
        self.summary_var = tk.BooleanVar(
            value=cp.getboolean("schedule", "summary_after_close", fallback=True)
        )
        tk.Checkbutton(
            gbox, text="15:00 另推收盘汇总（已合并到 15:05 复盘，建议不勾）",
            variable=self.summary_var,
            font=self.font_small, bg=CARD, fg=TEXT, activebackground=CARD,
        ).grid(row=2, column=0, columnspan=3, sticky="w", padx=6, pady=(6, 4))

        # 股票条件区：可滚动，新增股票不会把窗口撑爆
        stock_wrap = tk.Frame(win, bg=BG)
        stock_wrap.pack(fill="both", expand=True, padx=16, pady=(0, 4))
        canvas = tk.Canvas(stock_wrap, bg=BG, highlightthickness=0, height=200)
        scroll = tk.Scrollbar(stock_wrap, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        inner = tk.Frame(canvas, bg=BG)
        wid = canvas.create_window((0, 0), window=inner, anchor="nw")
        inner.bind(
            "<Configure>",
            lambda e: canvas.configure(scrollregion=canvas.bbox("all")),
        )
        canvas.bind(
            "<Configure>",
            lambda e: canvas.itemconfigure(wid, width=e.width),
        )
        bind_mousewheel(canvas, canvas)
        self._settings_inner = inner

        for sec in cp.sections():
            if not sec.lower().startswith("stock."):
                continue
            code = sec.split(".", 1)[1]
            name = cp.get(sec, "name", fallback=code).strip()
            self._stock_meta.append((sec, code, name))
            box = tk.LabelFrame(
                inner, text=" %s（%s） " % (name, code), font=self.font_bold,
                bg=CARD, fg=TEXT, padx=4, pady=2,
            )
            box.pack(fill="x", pady=(0, 8))
            defs = [
                ("涨跌幅阈值 %", "alert_pct", "float", False, 0, 100),
                ("急涨急跌 %", "fast_pct", "float", False, 0, 100),
                ("上破价（止盈）", "price_up", "float", True, 0, None),
                ("下破价（止损）", "price_down", "float", True, 0, None),
                ("换手率阈值 %", "turnover", "float", False, 0, 100),
            ]
            for col, (lab, key, kind, blank, lo, hi) in enumerate(defs):
                val = cp.get(sec, key, fallback="").strip()
                add_field(box, 0, col, lab, sec, key, val, kind, blank, lo, hi)

    def fill_auto_values(self):
        """按最近已收盘交易日数据，自动填入红框三项（上破/下破/换手）。"""
        if not getattr(self, "_stock_meta", None):
            return
        targets = {
            (it["section"], it["key"]): it for it in self.set_entries
            if it["key"] in ("price_up", "price_down", "turnover")
        }
        lines = []
        has_error = False
        self.settings_win.config(cursor="watch")
        self.settings_win.update_idletasks()
        try:
            for sec, code, name in self._stock_meta:
                try:
                    sug = auto_tune.suggest_for_stock(code, name)
                except Exception as e:
                    has_error = True
                    lines.append("%s（%s）：获取失败，保留原值（%s）" % (name, code, e))
                    continue
                up, down = sug["price_up"], sug["price_down"]
                to = sug.get("turnover")
                for key, val in (
                    ("price_up", auto_tune._fmt_price(up)),
                    ("price_down", auto_tune._fmt_price(down)),
                ):
                    ent = targets.get((sec, key))
                    if ent:
                        ent["entry"].delete(0, "end")
                        ent["entry"].insert(0, val)
                note = ""
                if to is None:
                    note = "；换手率未取到，保留原值"
                else:
                    ent = targets.get((sec, "turnover"))
                    if ent:
                        ent["entry"].delete(0, "end")
                        ent["entry"].insert(0, auto_tune._fmt_turnover(to))
                    note = "；换手率 %s%%" % auto_tune._fmt_turnover(to)
                lines.append("%s（%s）：上破 %s / 下破 %s%s" % (
                    name, code, auto_tune._fmt_price(up),
                    auto_tune._fmt_price(down), note,
                ))
        finally:
            self.settings_win.config(cursor="")
        title = "自动判断完成" if not has_error else "自动判断完成（部分失败）"
        messagebox.showinfo(
            title,
            "\n".join(lines) + "\n\n已填入输入框；点击「保存并生效」才会写入配置。",
            parent=self.settings_win,
        )

    def save_settings(self):
        updates = []
        try:
            for it in self.set_entries:
                raw = it["entry"].get().strip()
                if raw == "":
                    if not it["blank"]:
                        raise ValueError("「%s」不能为空" % it["label"])
                    updates.append((it["section"], it["key"], ""))
                    continue
                if it["kind"] == "int":
                    if not re.match(r"^\d+$", raw):
                        raise ValueError("「%s」必须是非负整数" % it["label"])
                    val = int(raw)
                    if it["lo"] is not None and val < it["lo"]:
                        raise ValueError("「%s」不能小于 %s" % (it["label"], it["lo"]))
                    if it["hi"] is not None and val > it["hi"]:
                        raise ValueError("「%s」不能大于 %s" % (it["label"], it["hi"]))
                    updates.append((it["section"], it["key"], str(val)))
                else:
                    val = float(raw)
                    if it["lo"] is not None and val < it["lo"]:
                        raise ValueError("「%s」不能小于 %s" % (it["label"], it["lo"]))
                    if it["hi"] is not None and val > it["hi"]:
                        raise ValueError("「%s」不能大于 %s" % (it["label"], it["hi"]))
                    if val == 0 and not it["blank"]:
                        updates.append((it["section"], it["key"], "0"))
                    else:
                        updates.append((it["section"], it["key"], fmt_num(val)))
        except ValueError as e:
            messagebox.showerror("填写有误", str(e), parent=self.settings_win)
            return

        # 检查上破价 >= 下破价
        by_sec = {}
        for sec, key, val in updates:
            by_sec.setdefault(sec, {})[key] = val
        for sec, kv in by_sec.items():
            up, down = kv.get("price_up", ""), kv.get("price_down", "")
            if up and down and float(up) <= float(down):
                if not messagebox.askyesno(
                    "请确认价位",
                    "上破价 %s 不高于下破价 %s，通常止盈价应高于止损价。仍要保存吗？" % (up, down),
                    parent=self.settings_win,
                ):
                    return

        updates.append((
            "schedule", "summary_after_close",
            "true" if self.summary_var.get() else "false",
        ))
        updates.append((
            "auto_tune", "enabled",
            "true" if self.auto_var.get() else "false",
        ))
        try:
            update_config_file(updates)
        except Exception as e:
            messagebox.showerror("保存失败", str(e), parent=self.settings_win)
            return
        self.settings_win.destroy()
        self.refresh()
        messagebox.showinfo(
            "已保存", "推送条件已保存，监控会在下一轮自动生效。"
        )

    def send_test(self):
        try:
            cfg = sa.load_config()
            ok = sa.push_message(
                cfg,
                "🧪 推送测试 · %s" % datetime.now().strftime("%H:%M"),
                "这是一条测试消息：股票预警推送通道正常。",
            )
        except Exception as e:
            messagebox.showerror("测试失败", str(e), parent=self.settings_win)
            return
        if ok:
            messagebox.showinfo(
                "测试结果", "已发送，请查看个人微信是否收到。", parent=self.settings_win
            )
        else:
            messagebox.showerror(
                "测试结果", "发送失败，请查看 logs 文件夹中的日志。", parent=self.settings_win
            )

    def loop(self):
        self.refresh()
        self.root.after(2000, self.loop)

    def refresh(self):
        now = datetime.now()
        self.clock.config(text=now.strftime("%Y-%m-%d %H:%M:%S"))
        hb = load_json(HEARTBEAT)
        pid = hb.get("pid")
        updated = parse_dt(hb.get("updated_at"))
        age = (now - updated).total_seconds() if updated else None
        alive = pid_alive(pid)
        fresh = age is not None and age <= 150
        phase = sa.market_phase(now)
        trading = sa.is_trading_day(now)
        stop_info = monitor_control.read_stop_flag()
        stopped_today = stop_info.get("date") == now.strftime("%Y-%m-%d")

        if alive and fresh:
            if phase == "休市":
                self.dot.config(fg=BLUE)
                self.status_main.config(text="运行中（休市待机）", fg=BLUE)
            else:
                self.dot.config(fg=GREEN)
                self.status_main.config(text="盘中监控运行中", fg=GREEN)
        elif alive and not fresh:
            self.dot.config(fg=ORANGE)
            self.status_main.config(text="进程在运行，但心跳超时", fg=ORANGE)
        else:
            if stopped_today:
                if stop_info.get("reason") == "scheduled":
                    self.dot.config(fg=BLUE)
                    self.status_main.config(text="收盘后已自动关闭", fg=BLUE)
                else:
                    self.dot.config(fg=MUTED)
                    self.status_main.config(
                        text="已手动关闭（今日不再自动拉起）", fg=MUTED)
            else:
                self.dot.config(fg=RED)
                if trading and phase in ("盘中", "午休", "盘后", "盘前"):
                    self.status_main.config(text="盘中监控未运行 ⚠", fg=RED)
                else:
                    self.status_main.config(text="未运行（当前休市）", fg=MUTED)

        started = hb.get("process_started_at", "")
        sub = []
        if not alive and stopped_today:
            stopped_at = parse_dt(stop_info.get("stopped_at"))
            if stopped_at:
                sub.append("关闭于 %s" % stopped_at.strftime("%H:%M:%S"))
            sub.append("下一交易日 09:15 自动启动｜点「启动监控」可立即恢复")
        else:
            if pid:
                sub.append("PID %s" % pid)
            if started:
                sub.append("启动于 %s" % started[11:19])
            if updated:
                sub.append("最近行情刷新 %s（%s）" % (
                    updated.strftime("%H:%M:%S"), age_text(updated)))
            if hb.get("last_error"):
                sub.append("最近错误：%s" % hb.get("last_error"))
        self.status_sub.config(text=" ｜ ".join(sub) if sub else "尚无心跳，请点左下角启动监控")

        weekday_names = "一二三四五六日"
        market = "今天 %s 周%s · %s · %s" % (
            now.strftime("%Y-%m-%d"), weekday_names[now.weekday()],
            "交易日" if trading else "休市日", phase,
        )
        self.market_line.config(text=market)
        cp = configparser.ConfigParser(inline_comment_prefixes=(";", "#"))
        interval = "20"
        try:
            with open(CONFIG, "r", encoding="utf-8-sig") as fp:
                cp.read_file(fp)
            interval = cp.get("monitor", "interval_seconds", fallback="20")
        except OSError:
            pass
        self.heartbeat_line.config(
            text="行情轮询：每 %s 秒｜交易时段外自动休眠不发请求｜行情日期以接口为准" % interval
        )

        rules = []
        for s in load_stocks():
            sec = "stock." + s["code"]
            parts = []
            ap = cp.get(sec, "alert_pct", fallback="5").strip()
            parts.append("涨±%s%%" % (ap or "0"))
            fp = cp.get(sec, "fast_pct", fallback="0").strip()
            fm = cp.get("monitor", "fast_minutes", fallback="5").strip()
            if fp and float(fp) > 0:
                parts.append("%s分急±%s%%" % (fm, fp))
            up = cp.get(sec, "price_up", fallback="").strip()
            down = cp.get(sec, "price_down", fallback="").strip()
            if up:
                parts.append("上破%s" % up)
            if down:
                parts.append("下破%s" % down)
            to = cp.get(sec, "turnover", fallback="0").strip()
            if to and float(to) > 0:
                parts.append("换手≥%s%%" % to)
            rules.append("%s %s" % (s["name"], " ".join(parts)))
        cd = cp.get("monitor", "cooldown_minutes", fallback="30").strip()
        self.rules_line.config(
            text="🔔 推送条件｜" + "；".join(rules) + "｜同类冷却%s分钟" % cd,
            wraplength=565,
        )

        # 持仓
        quotes = hb.get("quotes") or {}
        for child in self.rows_frame.winfo_children():
            child.destroy()
        headers = ["股票", "持仓", "成本", "现价", "涨跌幅", "浮盈"]
        for col, text in enumerate(headers):
            tk.Label(self.rows_frame, text=text, font=self.font_small, bg=CARD,
                     fg=MUTED, anchor="w" if col == 0 else "e").grid(
                row=0, column=col, sticky="ew", padx=4, pady=(0, 4))
        self.rows_frame.grid_columnconfigure(0, weight=2)
        for i in range(1, 6):
            self.rows_frame.grid_columnconfigure(i, weight=1)
        stocks = load_stocks()
        total_pnl = 0.0
        total_mv = 0.0
        total_cost = 0.0
        has_pnl = False
        if not stocks:
            tk.Label(self.rows_frame, text="暂无启用的股票，点「持仓管理」添加",
                     font=self.font_small, bg=CARD, fg=MUTED, anchor="w").grid(
                row=1, column=0, columnspan=6, sticky="w", padx=4, pady=6)
        for r, s in enumerate(stocks, start=1):
            q = quotes.get(s["code"]) or {}
            price = q.get("price")
            pct = q.get("pct")
            price_txt = "%.2f" % price if price is not None else "--"
            pct_txt = "%+.2f%%" % pct if pct is not None else "--"
            shares_txt = format_shares(s["shares"]) if s["shares"] else "--"
            cost_txt = fmt_num(s["cost"]) if s["cost"] else "--"
            pnl_txt, pnl_color = "--", TEXT
            if price is not None and s["cost"] and s["shares"]:
                pnl = (price - s["cost"]) * s["shares"]
                total_pnl += pnl
                total_mv += price * s["shares"]
                total_cost += s["cost"] * s["shares"]
                has_pnl = True
                pnl_txt = format(pnl, "+,.0f") + " 元"
                pnl_color = RED if pnl > 0 else (GREEN if pnl < 0 else TEXT)
            pct_color = MUTED
            if pct is not None:
                pct_color = RED if pct > 0 else (GREEN if pct < 0 else TEXT)
            tk.Label(self.rows_frame, text="%s %s" % (s["name"], s["code"]),
                     font=self.font, bg=CARD, fg=TEXT, anchor="w").grid(
                row=r, column=0, sticky="ew", padx=4, pady=2)
            tk.Label(self.rows_frame, text=shares_txt, font=self.font_small,
                     bg=CARD, fg=MUTED, anchor="e").grid(
                row=r, column=1, sticky="ew", padx=4, pady=2)
            tk.Label(self.rows_frame, text=cost_txt, font=self.font_small,
                     bg=CARD, fg=MUTED, anchor="e").grid(
                row=r, column=2, sticky="ew", padx=4, pady=2)
            tk.Label(self.rows_frame, text=price_txt, font=self.font_bold,
                     bg=CARD, fg=TEXT, anchor="e").grid(
                row=r, column=3, sticky="ew", padx=4, pady=2)
            tk.Label(self.rows_frame, text=pct_txt, font=self.font_bold,
                     bg=CARD, fg=pct_color, anchor="e").grid(
                row=r, column=4, sticky="ew", padx=4, pady=2)
            tk.Label(self.rows_frame, text=pnl_txt, font=self.font_bold,
                     bg=CARD, fg=pnl_color, anchor="e").grid(
                row=r, column=5, sticky="ew", padx=4, pady=2)
        self.rows_frame.rowconfigure(0, weight=0)
        if has_pnl and total_cost > 0:
            total_pct = total_pnl / total_cost * 100.0
            tcolor = RED if total_pnl > 0 else (GREEN if total_pnl < 0 else TEXT)
            self.pnl_total_label.config(
                text="合计 市值 %s｜浮盈 %s（%+.2f%%）" % (
                    format(total_mv, ",.0f"),
                    format(total_pnl, "+,.0f") + " 元", total_pct),
                fg=tcolor,
            )
        else:
            self.pnl_total_label.config(text="", fg=MUTED)
        # 持仓表：≤3 只全部显示；超过 3 只固定显示前 3 行并保留滚动条
        self.rows_frame.update_idletasks()
        self.rows_canvas.configure(scrollregion=self.rows_canvas.bbox("all"))
        if len(stocks) <= 3:
            self.rows_canvas.configure(height=max(48, self.rows_frame.winfo_reqheight()))
            self.rows_scroll.pack_forget()
        else:
            box = self.rows_frame.grid_bbox(0, 0, 5, 3)
            h = box[3] if box else 108
            self.rows_canvas.configure(height=max(60, h))
            if not self.rows_scroll.winfo_ismapped():
                self.rows_scroll.pack(side="right", fill="y")

        # 守护状态
        ws = load_json(WATCHDOG_STATUS)
        wdt = parse_dt(ws.get("updated_at"))
        amap = {
            "ok": "正常（监控在运行）",
            "started": "已自动拉起监控",
            "deduped": "已清理重复实例",
            "stopped": "今日已关闭（不自动拉起）",
            "outside": "非守护时段",
            "error": "异常",
        }
        if wdt and wdt.date() == now.date():
            wtext = "自动守护：%s 检查 · %s" % (
                wdt.strftime("%H:%M:%S"), amap.get(ws.get("action"), ws.get("action", "")))
            if ws.get("monitor_count"):
                wtext += "（%d 个进程）" % ws.get("monitor_count")
            if ws.get("last_error"):
                wtext += "｜错误：%s" % ws.get("last_error")
        else:
            wtext = "自动守护：今日尚未触发（交易日 09:15 起每分钟检查）"
        self.watchdog_line.config(text=wtext)

        rs = load_json(REVIEW_STATUS)
        rdt = parse_dt(rs.get("updated_at"))
        if rdt and rdt.date() == now.date():
            rtext = "收盘复盘：%s 执行 · %s" % (
                rdt.strftime("%H:%M:%S"), rs.get("result", ""))
        else:
            rtext = "收盘复盘：今日尚未执行（计划 15:05 自动推送）"
        self.review_line.config(text=rtext)

        auto_on = False
        try:
            auto_on = cp.getboolean("auto_tune", "enabled", fallback=False)
        except ValueError:
            auto_on = False
        if not auto_on:
            auto_txt = "自动更新未开启（设置里可勾选）"
        else:
            ast = load_json(AUTO_TUNE_STATUS)
            adt = parse_dt(ast.get("updated_at"))
            if adt:
                n = len(ast.get("stocks") or {})
                if ast.get("errors"):
                    detail = "%s，部分未取到" % adt.strftime("%m-%d %H:%M")
                elif n:
                    detail = "%s，%d只" % (adt.strftime("%m-%d %H:%M"), n)
                else:
                    detail = adt.strftime("%m-%d %H:%M")
                auto_txt = "自动 09:15 更新（%s）" % detail
            else:
                auto_txt = "自动 09:15 更新（今日待执行）"
        self.plan_line.config(
            text="%s｜守护 09:15–11:35/12:55–15:15｜复盘 15:05｜关闭 15:35" % auto_txt
        )

        tail = latest_log_tail(6)
        self.log_box.config(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.insert("end", tail)
        self.log_box.see("end")
        self.log_box.config(state="disabled")


def main():
    root = tk.Tk()
    try:
        root.iconbitmap(default=os.path.join(HERE, "logo.png"))
    except Exception:
        pass
    Panel(root)
    root.mainloop()


if __name__ == "__main__":
    main()