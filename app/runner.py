#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""容器入口：循环执行 ddns 主逻辑，间隔由环境变量 DDNS_INTERVAL 控制（秒）。"""

import os
import signal
import subprocess
import sys
import time

INTERVAL = int(os.environ.get("DDNS_INTERVAL", "300"))
SCRIPT = "/app/ddns.py"
_stop = False


def _handle_signal(signum, frame):
    global _stop
    _stop = True
    print(f"[runner] 收到信号 {signum}，等待当前轮结束后退出", flush=True)


def main():
    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    # 启动后先立即执行一次，再进入循环
    while True:
        started = time.time()
        try:
            result = subprocess.run(
                [sys.executable, SCRIPT],
                capture_output=True, text=True, timeout=180,
            )
            if result.stdout.strip():
                print(result.stdout, end="" if result.stdout.endswith("\n") else "\n", flush=True)
            if result.returncode != 0 and result.stderr.strip():
                print(f"[runner] 退出码 {result.returncode}: {result.stderr.strip()}", flush=True)
        except subprocess.TimeoutExpired:
            print("[runner] 单次执行超时 180s，已跳过", flush=True)
        except Exception as e:
            print(f"[runner] 执行异常: {e}", flush=True)

        if _stop:
            break

        # 按固定周期调度，扣除本次执行耗时
        elapsed = time.time() - started
        sleep_for = max(1, INTERVAL - elapsed)
        end_at = time.time() + sleep_for
        while time.time() < end_at and not _stop:
            time.sleep(min(5, end_at - time.time()))
        if _stop:
            break

    print("[runner] 已退出", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
