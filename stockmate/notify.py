"""Windows 桌面通知，只在這台電腦上顯示。"""

from __future__ import annotations

import logging
import os
import subprocess

log = logging.getLogger("stockmate")
# 文字從環境變數傳進去，股票名稱裡的特殊字元才不會被當成指令
SCRIPT = r"""$ErrorActionPreference = 'Stop'
[void][Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$toast = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$lines = $toast.GetElementsByTagName('text')
[void]$lines.Item(0).AppendChild($toast.CreateTextNode($env:STOCKMATE_TITLE))
[void]$lines.Item(1).AppendChild($toast.CreateTextNode($env:STOCKMATE_TEXT))
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($toast))
"""


def notify(title: str, text: str) -> None:
    log.info("通知：%s：%s", title, text)
    if os.name != "nt":
        return
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SCRIPT], check=True, capture_output=True, timeout=30,
                       stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
                       env=os.environ | {"STOCKMATE_TITLE": title, "STOCKMATE_TEXT": text})
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("桌面通知沒有跳出來，畫面上仍會提醒：%s", e)
