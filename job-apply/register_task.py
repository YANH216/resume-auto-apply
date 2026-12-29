# -*- coding: utf-8 -*-
"""注册 Windows 计划任务：

1) JobApplyAutoTwiceDaily：每个中国大陆工作日 10:00 与 15:00 运行 auto_run.py（正常投递）。
2) JobApplyAutoCatchUp：错过时段补跑——每天 10:15 起每小时一次（持续 11 小时）+ 登录时触发，
   运行 `auto_run.py --catch-up`：若当天最新计划时段（10:00 / 15:00）还没有运行记录，就补跑一次完整流程；
   已有记录时立即退出（不消耗浏览器/网络）。周末/法定节假日脚本内部会直接跳过。

直接调用项目 venv 的 pythonw.exe（不经过 PowerShell、不需要 ExecutionPolicy Bypass）。
"""

from __future__ import annotations

import base64
import subprocess
import sys

PS = r'''
$action = New-ScheduledTaskAction -Execute "<你的 job-apply 目录>\.venv\Scripts\pythonw.exe" -Argument "-X utf8 auto_run.py" -WorkingDirectory "<你的 job-apply 目录>"
$t1 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "10:00"
$t2 = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Monday,Tuesday,Wednesday,Thursday,Friday -At "15:00"
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
Register-ScheduledTask -TaskName "JobApplyAutoTwiceDaily" -Action $action -Trigger @($t1, $t2) -Settings $settings -Description "每个中国大陆工作日 10:00 与 15:00：猎聘/BOSS直聘/智联招聘/前程无忧 各自动投递 5 个岗位（resume-auto-apply）" -Force | Out-Null
$t = Get-ScheduledTask -TaskName "JobApplyAutoTwiceDaily"
Write-Output ("STATE=" + $t.State)
foreach ($tr in $t.Triggers) { Write-Output ("TRIGGER=" + $tr.StartBoundary + " " + $tr.DaysOfWeek) }
foreach ($a in $t.Actions) { Write-Output ("ACTION=" + $a.Execute + " " + $a.Arguments) }

# ---- 补跑任务：错过的 10:00 / 15:00 时段在电脑解锁/登录后补一次 ----
$catchAction = New-ScheduledTaskAction -Execute "<你的 job-apply 目录>\.venv\Scripts\pythonw.exe" -Argument "-X utf8 auto_run.py --catch-up" -WorkingDirectory "<你的 job-apply 目录>"
$catchHourly = New-ScheduledTaskTrigger -Once -At "10:15" -RepetitionInterval (New-TimeSpan -Minutes 60) -RepetitionDuration (New-TimeSpan -Hours 11)
$catchLogon = New-ScheduledTaskTrigger -AtLogOn
$catchSettings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
try {
    Register-ScheduledTask -TaskName "JobApplyAutoCatchUp" -Action $catchAction -Trigger @($catchHourly, $catchLogon) -Settings $catchSettings -Description "错过时段补跑：若当天最新时段（10:00/15:00）未运行过，则补跑一次 auto_run.py --catch-up" -Force -ErrorAction Stop | Out-Null
    $c = Get-ScheduledTask -TaskName "JobApplyAutoCatchUp"
    Write-Output ("CATCHUP_STATE=" + $c.State)
    foreach ($a in $c.Actions) { Write-Output ("CATCHUP_ACTION=" + $a.Execute + " " + $a.Arguments) }
} catch {
    Write-Output ("CATCHUP_ERR=" + $_.Exception.Message + "（新增任务需要管理员权限：请右键以管理员身份运行 register_task.py，或手动创建）")
}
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
