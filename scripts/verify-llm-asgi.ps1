param([ValidateSet('mock', 'real')][string]$Mode = 'mock',
    [string]$DockerExe
)

$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$reportDir = Join-Path $projectRoot '.cache/test-results/b05-a-asgi'
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$dockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$ollama = 'engrag-studio-ollama-1'
$clientName = "engrag-b05-asgi-$Mode-client"
New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
$outputPath = Join-Path $reportDir "$Mode-resources.jsonl"
if (Test-Path -LiteralPath $outputPath) { throw '本模式已有采样记录，请先人工核对；拒绝自动覆盖或重复推理。' }
$samples = [Collections.Generic.List[object]]::new()
$started = [DateTime]::UtcNow
$script:dockerCallId = 0

function Invoke-BoundedProcess {
    param([string]$Executable, [string[]]$ProcessArguments, [string]$LogPrefix, [int]$TimeoutSeconds = 12)
    # 固定参数逐项加引号，不经过shell；本入口拒绝含引号或尾随反斜杠的参数。
    foreach ($argument in $ProcessArguments) {
        if ($argument.Contains('"') -or $argument.EndsWith('\')) { throw '不支持的进程参数。' }
    }
    $quoted = ($ProcessArguments | ForEach-Object { '"' + $_ + '"' }) -join ' '
    $stdout = "$LogPrefix.stdout.log"
    $stderr = "$LogPrefix.stderr.log"
    $process = Start-Process -FilePath $Executable -ArgumentList $quoted -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $stdout -RedirectStandardError $stderr
    if (-not $process.WaitForExit($TimeoutSeconds * 1000)) {
        # 仅终止本次CLI进程；不会重启Engine或修改模型服务。
        $process.Kill()
        $process.WaitForExit(1000) | Out-Null
        '外部命令超时，已终止CLI并保留输出。' | Set-Content -LiteralPath "$LogPrefix.timeout.txt" -Encoding utf8
        throw '外部命令超时，停止新增负载。'
    }
    $process.Refresh()
    if ($process.ExitCode -ne 0) { throw "外部命令失败，退出码$($process.ExitCode)，保留输出。" }
    Get-Content -LiteralPath $stdout -Raw
}

function Invoke-BoundedDocker {
    param([string[]]$DockerArguments)
    $script:dockerCallId++
    Invoke-BoundedProcess -Executable $dockerExe -ProcessArguments $DockerArguments `
        -LogPrefix (Join-Path $reportDir "$Mode-docker-$script:dockerCallId")
}

function Read-Sample {
    $memory = Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory -OperationTimeoutSec 5
    $cpu = Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter "Name='_Total'" -OperationTimeoutSec 5
    $raw = Invoke-BoundedDocker @('--context', 'desktop-linux', 'stats', '--no-stream', '--format', '{{json .}}', $ollama)
    if (-not $raw) { throw '无法获取模型容器资源，停止新增负载。' }
    $stats = $raw | ConvertFrom-Json
    $stateRaw = Invoke-BoundedDocker @('--context', 'desktop-linux', 'inspect', $ollama, '--format', '{{json .State}}')
    $state = $stateRaw | ConvertFrom-Json
    try {
        $newEvents = @(Get-WinEvent -FilterHashtable @{LogName='System'; Id=2004; StartTime=$started.ToLocalTime()} -ErrorAction Stop)
    } catch {
        if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw '无法读取资源耗尽事件，停止新增负载。' }
        $newEvents = @()
    }
    $sample = [pscustomobject]@{
        time_utc = [DateTime]::UtcNow.ToString('o')
        mode = $Mode
        available_mib = [double]$memory.AvailableMBytes
        committed_bytes = [double]$memory.CommittedBytes
        commit_limit_bytes = [double]$memory.CommitLimit
        commit_headroom_bytes = [double]$memory.CommitLimit - [double]$memory.CommittedBytes
        host_cpu_percent = [double]$cpu.PercentProcessorTime
        ollama_memory = $stats.MemUsage
        ollama_memory_percent = [double]$stats.MemPerc.TrimEnd('%')
        ollama_cpu_percent = [double]$stats.CPUPerc.TrimEnd('%')
        ollama_running = $state.Running
        ollama_oom_killed = $state.OOMKilled
        new_resource_event_count = $newEvents.Count
    }
    $samples.Add($sample)
    $sample | ConvertTo-Json -Compress | Add-Content -LiteralPath $outputPath -Encoding utf8
    return $sample
}

function Test-Resources($sample) {
    $recent = @($samples | Where-Object { [DateTimeOffset]::Parse($_.time_utc).UtcDateTime -ge [DateTime]::UtcNow.AddSeconds(-10) })
    $growth = if ($recent.Count -gt 1) { $sample.committed_bytes - $recent[0].committed_bytes } else { 0 }
    if ($sample.commit_headroom_bytes -lt 8GB -or $sample.available_mib -lt 4096 -or
        $sample.ollama_memory_percent -gt 95 -or $growth -gt 4GB -or
        -not $sample.ollama_running -or $sample.ollama_oom_killed -or $sample.new_resource_event_count -gt 0) {
        throw '资源停止阈值触发，不再新增负载；保存现场。'
    }
}

# 核对现有服务，不启动、重建或清理容器与数据卷。
$contextRaw = Invoke-BoundedDocker @('context', 'inspect', 'desktop-linux')
$context = @($contextRaw | ConvertFrom-Json)
if ($context[0].Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw '仅允许现有本机Docker Desktop命名管道。' }
$beforeRaw = Invoke-BoundedDocker @('--context', 'desktop-linux', 'inspect', $ollama, 'engrag-studio-qdrant-1')
$beforeRaw | Set-Content -LiteralPath (Join-Path $reportDir "$Mode-containers-before.json") -Encoding utf8
$containers = @($beforeRaw | ConvertFrom-Json)
$modelContainer = $containers | Where-Object Name -EQ "/$ollama"
$qdrant = $containers | Where-Object Name -EQ '/engrag-studio-qdrant-1'
if (-not $modelContainer.State.Running -or $qdrant.State.Running) { throw '必须仅保持Ollama运行，Qdrant停止。' }
$hostConfig = $modelContainer.HostConfig
if ($hostConfig.Memory -ne 3GB -or $hostConfig.MemorySwap -ne 3GB -or
    $hostConfig.NanoCpus -ne 2000000000 -or $hostConfig.Privileged -or
    -not $hostConfig.ReadonlyRootfs -or @($hostConfig.PortBindings.PSObject.Properties).Count -ne 0) {
    throw '模型容器资源或隔离配置与受控恢复授权不一致。'
}
foreach ($setting in @('OLLAMA_NUM_PARALLEL=1', 'OLLAMA_MAX_LOADED_MODELS=1', 'OLLAMA_NO_CLOUD=1')) {
    if ($modelContainer.Config.Env -notcontains $setting) { throw "缺少受控配置$setting" }
}
if ($modelContainer.Config.Image -ne 'ollama/ollama:0.40.10@sha256:4c5b27871a3239a717048f9b93057680a51b60c8119a7016aebb57f938e25e35') {
    throw '模型镜像身份变化，停止验证。'
}
$initial = Read-Sample
Test-Resources $initial
if ($initial.commit_headroom_bytes -lt 12GB -or $initial.available_mib -lt 8192) { throw '未达到保守准入门槛，未启动客户端。' }
$network = if ($Mode -eq 'real') { 'engrag-studio_default' } else { 'none' }
$arguments = @('--context', 'desktop-linux', 'run', '--rm', '--name', $clientName, '--pull', 'never',
    '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
    '--memory', '384m', '--memory-swap', '384m', '--cpus', '1', '--network', $network,
    '--env', 'PYTHONDONTWRITEBYTECODE=1',
    '--mount', "type=bind,source=$projectRoot,target=/workspace")
if ($Mode -eq 'mock') {
    $arguments += @(
        '--env', 'ENGRAG_TEST_CHAT_ASGI_REPORT=/workspace/.cache/test-results/b05-a-asgi/mock-cases.json',
        'engrag-studio-verify:py3.12.15-uv0.13.5', '--offline', '--no-sync',
        'pytest', 'tests/integration/test_chat_asgi.py', '-q', '--capture=sys', '-p', 'no:cacheprovider',
        '--junitxml=/workspace/.cache/test-results/b05-a-asgi/mock-junit.xml')
} else {
    $arguments += @('engrag-studio-verify:py3.12.15-uv0.13.5', '--offline', '--no-sync',
        'python', 'tests/support/chat_asgi_probe.py')
}
$arguments | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $reportDir "$Mode-command.json") -Encoding utf8
$probeProcess = $null
try {
    $probeProcess = Start-Process -FilePath $dockerExe -ArgumentList $arguments -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $reportDir "$Mode-client.stdout.log") `
        -RedirectStandardError (Join-Path $reportDir "$Mode-client.stderr.log")
    while (-not $probeProcess.HasExited) {
        Test-Resources (Read-Sample)
        if (([DateTime]::UtcNow - $started).TotalSeconds -gt 150) { throw '超过150秒控制窗口。' }
        Start-Sleep -Seconds 2
        $probeProcess.Refresh()
    }
    $probeProcess.WaitForExit()
    $probeProcess.Refresh()
    if ($probeProcess.ExitCode -ne 0) { throw "客户端失败，退出码$($probeProcess.ExitCode)，不追加负载。" }
    Test-Resources (Read-Sample)
    Get-Content -LiteralPath (Join-Path $reportDir "$Mode-client.stdout.log")
    if ($Mode -eq 'real') {
        # 不新增请求，观察60秒保活到期后的资源回落。
        $idleUntil = [DateTime]::UtcNow.AddSeconds(65)
        while ([DateTime]::UtcNow -lt $idleUntil) {
            Start-Sleep -Seconds 3
            Test-Resources (Read-Sample)
        }
        Invoke-BoundedDocker @('--context', 'desktop-linux', 'exec', $ollama, 'ollama', 'ps') |
            Set-Content -LiteralPath (Join-Path $reportDir 'models-after-idle.txt') -Encoding utf8
    }
} catch {
    $_.Exception.Message | Set-Content -LiteralPath (Join-Path $reportDir "$Mode-alarm.txt") -Encoding utf8
    if ($probeProcess -and -not $probeProcess.HasExited) {
        # 只终止此次客户端；断开HTTP不保证模型立即停算，后续保留服务现场。
        try {
            Invoke-BoundedDocker @('--context', 'desktop-linux', 'stop', '--time', '1', $clientName) | Out-Null
        } catch {
            # Engine无响应时不能声称容器已停；明确保存二次失败，不继续推理。
            $_.Exception.Message | Set-Content -LiteralPath (Join-Path $reportDir "$Mode-client-stop-failed.txt") -Encoding utf8
        }
    }
    throw
} finally {
    $samples | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath (Join-Path $reportDir "$Mode-resources.json") -Encoding utf8
    try {
        Invoke-BoundedDocker @('--context', 'desktop-linux', 'inspect', $ollama, 'engrag-studio-qdrant-1') |
            Set-Content -LiteralPath (Join-Path $reportDir "$Mode-containers-after.json") -Encoding utf8
    } catch {
        $_.Exception.Message | Set-Content -LiteralPath (Join-Path $reportDir "$Mode-final-inspect-failed.txt") -Encoding utf8
        throw
    }
}
