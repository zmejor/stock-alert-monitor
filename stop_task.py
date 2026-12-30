# -*- coding: utf-8 -*-
"""交易日收盘后自动关闭盘中监控（计划任务 StockAlert-Stop，15:35 触发）。"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import monitor_control


def main():
    monitor_control.stop_monitor("scheduled")


if __name__ == "__main__":
    main()