"""啟動股伴並看著它：當掉或程式改版時自動重開。

    python -m stockmate [連接埠]
    python -m stockmate autostart [off]    登入 Windows 時自動啟動（或取消）
"""

import os
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from stockmate.web import ALREADY_RUNNING, ROOT, UPDATED, main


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


if __name__ == "__main__":
    args = sys.argv[1:]
    if args[:1] == ["autostart"]:
        if os.name != "nt":
            sys.exit("自動啟動只支援 Windows")
        print(autostart(args[1:] != ["off"], Path(os.environ["APPDATA"], "Microsoft/Windows/Start Menu/Programs/Startup")))
        sys.exit()
    port = int(args[0]) if args else 8000
    if "--child" in args:
        threading.Thread(target=exit_with_parent, daemon=True).start()
        code = 1
        try:
            main(port, supervised=True)
            code = 0
        except SystemExit as exc:
            code = exc.code
        except Exception:
            traceback.print_exc()
        sys.stdout.flush()
        os._exit(code)  # 上面的執行緒還在讀 stdin，正常結束會一直等它
    else:
        sys.exit(supervise(port))
