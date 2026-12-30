# 注册/重建本地 Windows 计划任务：StockAlert-Watchdog、StockAlert-Review、StockAlert-Stop
# 用法：在 PowerShell 中执行本脚本；加 -DryRun 只检查路径，不注册任务
param([switch]$DryRun)
$ErrorActionPreference = 'Stop'
$dir = $PSScriptRoot
if (-not $dir) { $dir = Split-Path -Parent $MyInvocation.MyCommand.Path }
$pyw = Join-Path $dir 'python\pythonw.exe'
if (-not (Test-Path -LiteralPath $pyw)) {
    $pyw = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python312\pythonw.exe'
}
if (-not (Test-Path -LiteralPath $pyw)) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $pyw = $cmd.Source }
}
if (-not (Test-Path -LiteralPath $pyw)) {
    throw '找不到 pythonw.exe，请确认程序目录完整（便携版应包含 python 子目录）'
}
if ($DryRun) {
    Write-Output "dir=$dir"
    Write-Output "pyw=$pyw"
    return
}
$anchorDate = (Get-Date).Date.AddDays(-7).ToString('yyyy-MM-dd')
$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$userXml = [System.Security.SecurityElement]::Escape($user)
$pywXml = [System.Security.SecurityElement]::Escape($pyw)
$dirXml = [System.Security.SecurityElement]::Escape($dir)

$template = @'
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>__USER__</Author>
    <Description>__DESC__</Description>
  </RegistrationInfo>
  <Triggers>
__TRIGGERS__
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>__USER__</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT5M</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>__PYW__</Command>
      <Arguments>"__DIR__\__SCRIPT__"</Arguments>
      <WorkingDirectory>__DIR__</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
'@

function New-TaskXml($desc, $triggers, $scriptName) {
    $s = $template.Replace('__USER__', $userXml)
    $s = $s.Replace('__DESC__', [System.Security.SecurityElement]::Escape($desc))
    $s = $s.Replace('__TRIGGERS__', $triggers)
    $s = $s.Replace('__PYW__', $pywXml)
    $s = $s.Replace('__DIR__', $dirXml)
    $s = $s.Replace('__SCRIPT__', [System.Security.SecurityElement]::Escape($scriptName))
    $s = $s.Replace('2026-01-05', $anchorDate)
    return $s
}

function Register-XmlTask($name, $xml) {
    $tmp = Join-Path $env:TEMP ("$name.xml")
    [System.IO.File]::WriteAllText($tmp, $xml, [System.Text.Encoding]::Unicode)
    $out = & schtasks.exe /Create /TN $name /XML $tmp /F 2>&1
    if ($LASTEXITCODE -ne 0) { throw "注册任务 $name 失败：$out" }
    Write-Output "已注册：$name"
}

$watchdogTriggers = @'
    <CalendarTrigger>
      <StartBoundary>2026-01-05T09:15:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek><Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
      <Repetition>
        <Interval>PT1M</Interval>
        <Duration>PT2H20M</Duration>
        <StopAtDurationEnd>true</StopAtDurationEnd>
      </Repetition>
    </CalendarTrigger>
    <CalendarTrigger>
      <StartBoundary>2026-01-05T12:55:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek><Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
      <Repetition>
        <Interval>PT1M</Interval>
        <Duration>PT2H20M</Duration>
        <StopAtDurationEnd>true</StopAtDurationEnd>
      </Repetition>
    </CalendarTrigger>
'@

$reviewTriggers = @'
    <CalendarTrigger>
      <StartBoundary>2026-01-05T15:05:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek><Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>
'@

$stopTriggers = @'
    <CalendarTrigger>
      <StartBoundary>2026-01-05T15:35:00</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByWeek>
        <DaysOfWeek><Monday/><Tuesday/><Wednesday/><Thursday/><Friday/></DaysOfWeek>
        <WeeksInterval>1</WeeksInterval>
      </ScheduleByWeek>
    </CalendarTrigger>
'@

Register-XmlTask 'StockAlert-Watchdog' (
    New-TaskXml '股票预警本地守护：交易日交易时段每分钟检查并拉起盘中监控' $watchdogTriggers 'watchdog.py'
)
Register-XmlTask 'StockAlert-Review' (
    New-TaskXml '股票预警本地收盘复盘：交易日 15:05 推送巡检复盘到微信' $reviewTriggers 'review_task.py'
)
Register-XmlTask 'StockAlert-Stop' (
    New-TaskXml '股票预警收盘自动关闭：交易日 15:35 结束盘中监控，下一个交易日 09:15 由守护任务拉起' $stopTriggers 'stop_task.py'
)

Get-ScheduledTask -TaskName 'StockAlert-*' | Select-Object TaskName, State | Format-Table -AutoSize

# 桌面快捷方式 + 开机自启（登录后后台启动监控）
try {
    $ws = New-Object -ComObject WScript.Shell
    $desktopLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) '股票预警监控.lnk'
    $lnk = $ws.CreateShortcut($desktopLnk)
    $lnk.TargetPath = $pyw
    $lnk.Arguments = 'status_panel.pyw'
    $lnk.WorkingDirectory = $dir
    $lnk.Description = '股票预警监控状态面板'
    $lnk.Save()
    $startupLnk = Join-Path ([Environment]::GetFolderPath('Startup')) '股票预警监控.lnk'
    $lnk2 = $ws.CreateShortcut($startupLnk)
    $lnk2.TargetPath = $pyw
    $lnk2.Arguments = 'stock_alert.py'
    $lnk2.WorkingDirectory = $dir
    $lnk2.Description = '股票预警后台监控'
    $lnk2.Save()
    Write-Output '已创建桌面快捷方式和开机自启快捷方式'
} catch {
    Write-Output ('创建快捷方式失败（不影响计划任务）：' + $_.Exception.Message)
}