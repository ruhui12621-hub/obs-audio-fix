param(
    [switch]$Auto      # 不等待结尾倒计时（自动化 / 测试用）
)

$ErrorActionPreference = 'Stop'

# ---------- 常量 ----------
$RenderRoot   = 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\Render'
$NameProp     = '{b3f8fa53-0004-438e-9003-51a46e139bfc},6'   # 设备友好名（如 EarPods）
$DescProp     = '{a45c254e-df1c-4efd-8020-67d146a850e0},2'   # 设备类型描述（如 头戴式耳机）
$ObsConfigDir = Join-Path $env:APPDATA 'obs-studio'
$ProfilesDir  = Join-Path $ObsConfigDir 'basic\profiles'
$MaxBackup    = 10
$CloseTimeout = 25   # 等待 OBS 退出的秒数
$HoldSeconds  = 10   # 结束后窗口停留秒数

function Say {
    param(
        [Parameter(Position = 0)][string]$Msg,
        [Parameter(Position = 1)][ValidateSet('info', 'ok', 'fix', 'warn', 'err', 'step')][string]$Level = 'info'
    )
    switch ($Level) {
        'ok'   { Write-Host "[ OK ] $Msg" -ForegroundColor Green }
        'fix'  { Write-Host "[修复] $Msg" -ForegroundColor Yellow }
        'warn' { Write-Host "[注意] $Msg" -ForegroundColor Yellow }
        'err'  { Write-Host "[错误] $Msg" -ForegroundColor Red }
        'step' { Write-Host ""; Write-Host ">> $Msg" -ForegroundColor Cyan }
        default { Write-Host "       $Msg" }
    }
}

# 结尾不要求按键：倒计时自动关窗，按键可立即关
function Wait-Close {
    param([int]$Code = 0, [int]$Seconds = $HoldSeconds)
    if ($Auto) { exit $Code }
    Write-Host ""
    for ($i = $Seconds; $i -gt 0; $i--) {
        try { Write-Host -NoNewline "`r  窗口将在 $i 秒后自动关闭（按任意键立即关闭）   " -ForegroundColor DarkGray } catch { }
        try {
            if ($Host.UI.RawUI.KeyAvailable) {
                $null = $Host.UI.RawUI.ReadKey('NoEcho,IncludeKeyDown')
                break
            }
        } catch { }
        Start-Sleep -Seconds 1
    }
    exit $Code
}

# ---------- 枚举音频播放设备 ----------
function Get-RenderDevices {
    $list = @()
    if (-not (Test-Path $RenderRoot)) { return $list }
    foreach ($k in Get-ChildItem $RenderRoot) {
        $state = (Get-ItemProperty $k.PSPath -ErrorAction SilentlyContinue).DeviceState
        $name  = ''
        $desc  = ''
        $pk    = Join-Path $k.PSPath 'Properties'
        if (Test-Path $pk) {
            $props = Get-ItemProperty $pk -ErrorAction SilentlyContinue
            if ($props) {
                $name = $props.$NameProp
                $desc = $props.$DescProp
            }
        }
        # 显示名尽量和 Windows 声音设置一致：头戴式耳机 (EarPods)
        $disp = $name
        if ($desc -and $name -and $desc -ne $name) { $disp = "$desc ($name)" }
        elseif (-not $disp) { $disp = $desc }
        $list += [pscustomobject]@{ Guid = $k.PSChildName; State = [int]$state; Name = $disp; Raw = $name; Desc = $desc }
    }
    return $list
}

function Find-ObsExe {
    $candidates = @(
        'C:\Program Files\obs-studio\bin\64bit\obs64.exe',
        'C:\Program Files (x86)\obs-studio\bin\64bit\obs64.exe',
        'D:\Program Files\obs-studio\bin\64bit\obs64.exe',
        'D:\obs-studio\bin\64bit\obs64.exe'
    )
    foreach ($c in $candidates) { if (Test-Path $c) { return $c } }
    $p = Get-Process obs64 -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($p -and $p.Path) { return $p.Path }
    return $null
}

# 用 WMI 启动 OBS：父进程是 WmiPrvSE，不会跟着本窗口一起被结束
function Start-ObsDetached {
    param([string]$ExePath)
    $dir = Split-Path $ExePath
    try {
        $r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
            CommandLine      = '"' + $ExePath + '"'
            CurrentDirectory = $dir
        } -ErrorAction Stop
        if ($r -and $r.ReturnValue -eq 0) { return $true }
    } catch { }
    try {
        Start-Process -FilePath $ExePath -WorkingDirectory $dir
        return $true
    } catch {
        return $false
    }
}

# 读当前日志判断是否正在录制 / 推流（避免误杀）
function Get-ObsLiveOutput {
    $res = [pscustomobject]@{ Recording = $false; Streaming = $false; Log = $null }
    $logs = Get-ChildItem (Join-Path $ObsConfigDir 'logs') -Filter '*.txt' -ErrorAction SilentlyContinue
    if (-not $logs) { return $res }
    $log = $logs | Sort-Object LastWriteTime -Descending | Select-Object -First 1
    $res.Log = $log
    $rec = $false
    $str = $false
    foreach ($l in (Get-Content $log.FullName -ErrorAction SilentlyContinue)) {
        if     ($l -match 'Recording Start')  { $rec = $true }
        elseif ($l -match 'Recording Stop')   { $rec = $false }
        if     ($l -match 'Streaming Start')  { $str = $true }
        elseif ($l -match 'Streaming Stop')   { $str = $false }
    }
    $res.Recording = $rec
    $res.Streaming = $str
    return $res
}

trap {
    Write-Host ""
    Write-Host "[错误] $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "如果反复失败，可直接到 OBS：设置 - 音频 - 监听设备，手动选一次你的耳机。" -ForegroundColor Gray
    Wait-Close 1
}

# ---------- 开始 ----------
Write-Host ""
Write-Host "  ===== OBS 声音 / 监听设备 一键修复 =====" -ForegroundColor White
Write-Host "  全程无需输入，打开后自动完成并重启 OBS" -ForegroundColor DarkGray

if (-not (Test-Path $ProfilesDir)) {
    Say "找不到 OBS 配置目录：$ProfilesDir" 'err'
    Say '请先启动一次 OBS，让它生成配置文件。'
    Wait-Close 1
}

# ---------- 扫描设备 ----------
Say '扫描系统播放设备' 'step'
$devices = @(Get-RenderDevices)
$active  = @($devices | Where-Object { $_.State -eq 1 })

if ($active.Count -eq 0) {
    Say '系统里没有处于"已启用"状态的播放设备，请先插好耳机/音箱并在 Windows 声音设置里启用。' 'err'
    Wait-Close 1
}
Say "共找到 $($devices.Count) 个播放设备，其中 $($active.Count) 个可用："
foreach ($d in $active) { Say "  - $($d.Name)   [$($d.Guid)]" }

# ---------- 需要时先关闭 OBS ----------
$wasRunning = $false
if (Get-Process obs64 -ErrorAction SilentlyContinue) {
    Say 'OBS 正在运行' 'step'

    $live = Get-ObsLiveOutput
    if ($live.Recording -or $live.Streaming) {
        $what = @()
        if ($live.Recording) { $what += '录制' }
        if ($live.Streaming) { $what += '推流' }
        Say "OBS 正在$(($what -join '/'))中，为避免中断文件，本次已取消，未做任何修改。" 'err'
        Say '请先停止录制/推流，再双击一次本工具。'
        Wait-Close 1
    }

    # 直接关闭，不再询问（配置只在退出时才写回磁盘）
    & taskkill.exe /IM obs64.exe | Out-Null
    $deadline = (Get-Date).AddSeconds($CloseTimeout)
    while ((Get-Process obs64 -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 500
    }
    if (Get-Process obs64 -ErrorAction SilentlyContinue) {
        Say "OBS 在 $CloseTimeout 秒内没有退出（可能弹了确认框）。" 'err'
        Say '请手动关闭 OBS 后再双击一次本工具。'
        Wait-Close 1
    }
    $wasRunning = $true
    Say '已自动关闭 OBS。' 'ok'
}

# ---------- 逐个配置检查 / 修复 ----------
$fixedCount = 0
$profiles   = @(Get-ChildItem $ProfilesDir -Directory -ErrorAction SilentlyContinue)
if ($profiles.Count -eq 0) {
    Say 'OBS 里还没有任何配置文件（Profile），请先在 OBS 里创建/打开一次。' 'err'
    Wait-Close 1
}

foreach ($prof in $profiles) {
    $ini = Join-Path $prof.FullName 'basic.ini'
    if (-not (Test-Path $ini)) { continue }

    Say "检查配置：$($prof.Name)" 'step'

    $text  = [System.IO.File]::ReadAllText($ini, [System.Text.Encoding]::UTF8)
    $mId   = [regex]::Match($text, '(?m)^MonitoringDeviceId=[ \t]*(.*?)[ \t]*\r?$')
    $mName = [regex]::Match($text, '(?m)^MonitoringDeviceName=[ \t]*(.*?)[ \t]*\r?$')

    if (-not $mId.Success) {
        Say '这个配置没有单独的监听设备项（使用 OBS 默认设备），无需处理。' 'ok'
        continue
    }

    $oldIdRaw = $mId.Groups[1].Value.Trim()
    $oldName  = if ($mName.Success) { $mName.Groups[1].Value.Trim() } else { '' }
    $gm       = [regex]::Match($oldIdRaw, '\{[0-9a-fA-F\-]{36}\}')
    $oldGuid  = if ($gm.Success) { $gm.Value } else { '' }

    if (-not $oldGuid -or $oldGuid -eq '{00000000-0000-0000-0000-000000000000}') {
        Say '监听设备设为"默认设备"，无需处理。' 'ok'
        continue
    }

    $hit = $devices | Where-Object { $_.Guid -eq $oldGuid } | Select-Object -First 1
    if ($hit -and $hit.State -eq 1) {
        Say "监听设备正常：$($hit.Name)，无需修复。" 'ok'
        continue
    }

    # ---- 需要修复 ----
    if ($hit) {
        Say "监听设备「$oldName」状态异常（State=$($hit.State)），需要修复。" 'warn'
    } else {
        Say '监听设备 ID 已失效（设备被系统重新识别过），需要修复：' 'warn'
        Say "  $oldGuid"
    }

    # 1) 同名设备找回新 ID（兼容"头戴式耳机 (EarPods)" / "EarPods" / "头戴式耳机" 三种写法）
    $target = $null
    if ($oldName) {
        $same = @($active | Where-Object {
                $_.Name -eq $oldName -or $_.Raw -eq $oldName -or $_.Desc -eq $oldName
            })
        if ($same.Count -ge 1) {
            $target = $same[0]
            if ($same.Count -gt 1) { Say "有 $($same.Count) 个同名设备，已自动选用第一个：$($target.Name)" 'warn' }
        }
    }
    # 2) 找不到同名就用唯一可用设备
    if (-not $target -and $active.Count -eq 1) {
        $target = $active[0]
        Say "原设备已不在，已自动改用唯一可用设备：$($target.Name)" 'warn'
    }
    # 3) 还有多个设备时，用排在最前的那个
    if (-not $target) {
        $target   = $active[0]
        Say "无法确定原设备，已自动选用第一个可用设备：$($target.Name)" 'warn'
        Say '如需指定，请到 OBS 设置 - 音频 - 监听设备 手动选一次。'
    }

    $newIdRaw = '{0.0.0.00000000}.' + $target.Guid

    # 备份
    $stamp  = Get-Date -Format 'yyyyMMdd-HHmmss'
    $backup = "$ini.bak-$stamp"
    Copy-Item $ini $backup -Force
    Say "已备份原配置：$(Split-Path $backup -Leaf)" 'ok'

    $newText = [regex]::Replace($text, '(?m)^MonitoringDeviceId=.*$', "MonitoringDeviceId=$newIdRaw")
    if ($mName.Success) {
        $newText = [regex]::Replace($newText, '(?m)^MonitoringDeviceName=.*$', "MonitoringDeviceName=$($target.Name)")
    }
    [System.IO.File]::WriteAllText($ini, $newText, (New-Object System.Text.UTF8Encoding($true)))

    Say "监听设备已修正为：$($target.Name)" 'fix'
    Say "  原值 $oldIdRaw"
    Say "  新值 $newIdRaw"
    $fixedCount++

    # 备份只留最近若干个
    $old = Get-ChildItem "$ini.bak-*" -ErrorAction SilentlyContinue |
           Sort-Object LastWriteTime -Descending | Select-Object -Skip $MaxBackup
    if ($old) { $old | Remove-Item -Force -ErrorAction SilentlyContinue }
}

# ---------- 重新打开 OBS 并验证 ----------
$exe = Find-ObsExe
if ($wasRunning) {
    if ($exe) {
        Say '重新启动 OBS' 'step'
        if (-not (Start-ObsDetached $exe)) {
            Say '拉起 OBS 失败，请手动打开它（配置已经修好了，效果一样）。' 'warn'
        }
        if ($fixedCount -eq 0) { Say '（本来无需修复，已把你刚才的 OBS 重新打开）' }
        Start-Sleep -Seconds 8

        $log = Get-ChildItem (Join-Path $ObsConfigDir 'logs') -Filter '*.txt' -ErrorAction SilentlyContinue |
               Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($log) {
            $lines   = Get-Content $log.FullName -ErrorAction SilentlyContinue
            $bad     = @($lines | Where-Object { $_ -match 'audio_monitor_init_wasapi.*Failed' })
            $devLine = $lines | Where-Object { $_ -match 'Audio monitoring device' } | Select-Object -First 1
            if ($bad.Count -gt 0) {
                Say '新日志里监听设备仍初始化失败，请到 OBS 设置 - 音频 - 监听设备 手动选一次。' 'err'
                foreach ($b in $bad) { Say "  $b" }
            } else {
                Say '新日志验证通过：监听设备可以正常初始化。' 'ok'
                if ($devLine) { Say "  $devLine" }
            }
        }
    } else {
        Say '没找到 obs64.exe，请手动打开 OBS。' 'warn'
    }
}

# ---------- 结果 ----------
Write-Host ""
if ($fixedCount -gt 0) {
    Write-Host "  ===== 完成：已修复 $fixedCount 个配置 =====" -ForegroundColor Green
} else {
    Write-Host "  ===== 完成：所有配置都正常，无需修复 =====" -ForegroundColor Green
}
Write-Host ""
Write-Host "  别忘了（只需做一次）：" -ForegroundColor White
Write-Host "  Windows 设置 - 系统 - 声音 - 音量合成器，把 OBS 那一行的滑块拉到 100%。" -ForegroundColor Gray
Write-Host "  之前滑块是灰的，是因为 OBS 没有输出声音；修好后就能拖动了。" -ForegroundColor Gray

Wait-Close 0
