"""啟動股伴並看著它：當掉或程式改版時自動重開。

    python -m stockmate [連接埠] [--open]      --open 會打開瀏覽器
    python -m stockmate autostart [off]        登入 Windows 時自動啟動（或取消）
"""

import os
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from urllib.request import ProxyHandler, build_opener

from stockmate.web import ALREADY_RUNNING, ROOT, UPDATED, main


def running(port: int) -> bool:
    try:
        with build_opener(ProxyHandler({})).open(f"http://127.0.0.1:{port}/api/live", timeout=5) as reply:
            return reply.status == 200
    except (OSError, ValueError):
        return False


def open_when_ready(port: int) -> None:
    for _ in range(60):
        if running(port):
            webbrowser.open(f"http://127.0.0.1:{port}")
            return
        time.sleep(1)


def supervise(port: int) -> int:
    # shortcut: 只會重開伺服器，這個檔案自己改版時要手動重開一次
    while True:
        child = subprocess.Popen([sys.executable, "-X", "utf8", "-m", "stockmate", str(port), "--child"], stdin=subprocess.PIPE, cwd=ROOT)
        try:
            code = child.wait()
        except KeyboardInterrupt:
            child.wait()
            return 0
        if code in (0, ALREADY_RUNNING):
            return code
        if code == UPDATED:
            print("程式已更新，重新啟動", flush=True)
        else:
            print("股伴意外停止，5 秒後重新啟動", flush=True)
            time.sleep(5)


def exit_with_parent() -> None:
    sys.stdin.buffer.read()  # 視窗被關掉時管線會中斷，伺服器跟著結束，不會留在背景
    os._exit(0)


def autostart(on: bool, folder: Path) -> str:
    script = folder / "StockMate.cmd"
    if not on:
        script.unlink(missing_ok=True)
        return "已取消自動啟動"
    root, python = (str(p).replace("%", "%%") for p in (ROOT, sys.executable))
    script.write_text(f'@echo off\nstart "StockMate" /min /D "{root}" "{python}" -X utf8 -m stockmate\n', encoding="mbcs")
    return f"以後登入 Windows 就會自動啟動（{script}）"


def run_child(port: int) -> None:
    threading.Thread(target=exit_with_parent, daemon=True).start()
    code = 1
    try:
        main(port, supervised=True)
        code = 0
    except SystemExit as e:
        code = e.code
    except Exception:
        traceback.print_exc()
    sys.stdout.flush()
    os._exit(code)  # 上面的執行緒還在讀 stdin，正常結束會一直等它


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["autostart"]:
        if os.name != "nt":
            sys.exit("自動啟動只支援 Windows")
        print(autostart(args[1:] != ["off"], Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Startup")))
        sys.exit()
    numbers = [a for a in args if a.isdigit()]
    port = int(numbers[0]) if numbers else 8000
    if "--child" in args:
        run_child(port)
    if "--open" in args:
        if running(port):
            print("股伴已經在執行，直接打開畫面。", flush=True)
            webbrowser.open(f"http://127.0.0.1:{port}")
            sys.exit()
        threading.Thread(target=open_when_ready, args=(port,), daemon=True).start()
    sys.exit(supervise(port))
