# -*- coding: utf-8 -*-
"""注册 Windows 计划任务：每个中国大陆工作日 10:00 与 15:00 运行 auto_run.py。

直接调用项目 venv 的 pythonw.exe（不经过 PowerShell、不需要 ExecutionPolicy Bypass）。
任务名：JobApplyAutoTwiceDaily
"""

from __future__ import annotations

import base64
import subprocess
import sys

PS = r'''
$action = New-ScheduledTaskAction -Execute "E:\workspace\job-apply\.venv\Scripts\pythonw.exe" -Argument "-X utf8 auto_run.py" -WorkingDirectory "E:\workspace\job-apply"
$t1 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "10:00"
$t2 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "15:00"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "JobApplyAutoTwiceDaily" -Action $action -Trigger @($t1, $t2) -Settings $settings -Description "每个中国大陆工作日 10:00 与 15:00：猎聘/BOSS直聘/智联招聘/前程无忧 各自动投递 5 个岗位（resume-auto-apply）" -Force | Out-Null
$t = Get-ScheduledTask -TaskName "JobApplyAutoTwiceDaily"
Write-Output ("STATE=" + $t.State)
foreach ($tr in $t.Triggers) { Write-Output ("TRIGGER=" + $tr.StartBoundary + " " + $tr.DaysOfWeek) }
foreach ($a in $t.Actions) { Write-Output ("ACTION=" + $a.Execute + " " + $a.Arguments) }
'''


def main() -> int:
    enc = base64.b64encode(PS.encode("utf-16-le")).decode("ascii")
    r = subprocess.run(["powershell", "-NoProfile", "-EncodedCommand", enc], capture_output=True, text=True, encoding="utf-8", errors="replace")
    print((r.stdout or "").strip())
    if r.returncode != 0:
        print("ERR:", (r.stderr or "")[:500])
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
