"""Windows 桌面通知，只在這台電腦上顯示。"""

from __future__ import annotations

import logging
import os
import subprocess

log = logging.getLogger("stockmate")
# 文字走環境變數，股票名稱裡的特殊字元不會被當成指令
SCRIPT = r"""$ErrorActionPreference='Stop'
[void][Windows.UI.Notifications.ToastNotificationManager,Windows.UI.Notifications,ContentType=WindowsRuntime]
$x=[Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$n=$x.GetElementsByTagName('text')
[void]$n.Item(0).AppendChild($x.CreateTextNode($env:STOCKMATE_TITLE))
[void]$n.Item(1).AppendChild($x.CreateTextNode($env:STOCKMATE_TEXT))
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe').Show([Windows.UI.Notifications.ToastNotification]::new($x))
"""


def notify(title: str, text: str) -> None:
    log.info("%s：%s", title, text)
    if os.name != "nt":
        return
    try:
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SCRIPT], check=True, capture_output=True, timeout=30,
                       stdin=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW, env={**os.environ, "STOCKMATE_TITLE": title, "STOCKMATE_TEXT": text})
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("桌面通知失敗，畫面上仍會提醒：%s", exc)
