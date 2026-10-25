param([ValidateSet('b1', 'b2', 'b3', 'b3-128')][string]$Stage,
    [string]$DockerExe
)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$reportDir = Join-Path $projectRoot ".cache/test-results/b05-b/$Stage"
New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
$Mode = $Stage
$isReal = $Stage -in @('b3','b3-128')
$outputPath = Join-Path $reportDir "$Mode-resources.jsonl"
if (Test-Path -LiteralPath $outputPath) { throw '已有本批结果，拒绝覆盖或自动重复真实请求。' }
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$dockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$ollama = 'engrag-studio-ollama-1'
$clientName = "engrag-b05-$Stage-client"
$started = [DateTime]::UtcNow
$samples = [Collections.Generic.List[object]]::new()
$script:dockerCallId = 0
# 复用B05-A已验证的有界CLI与资源阈值函数，只装载定义，不执行其探针主流程。
$errors = $null
$tokens = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'verify-llm-asgi.ps1'), [ref]$tokens, [ref]$errors)
if ($errors) { throw '资源保护脚本语法无效。' }
$definitions = $ast.FindAll({param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -in @('Invoke-BoundedProcess', 'Invoke-BoundedDocker', 'Test-Resources')}, $true)
if ($definitions.Count -ne 3) { throw '资源保护函数不完整。' }
foreach ($definition in $definitions) { Invoke-Expression $definition.Extent.Text }
. (Join-Path $PSScriptRoot 'windows-resources.ps1')

function Read-Sample {
    $memory = Get-WindowsResourceSnapshot
    $stats = Invoke-BoundedDocker @('--context','desktop-linux','stats','--no-stream','--format','{{json .}}',$ollama) | ConvertFrom-Json
    $state = Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'--format','{{json .State}}') | ConvertFrom-Json
    try { $events = @(Get-WinEvent -FilterHashtable @{LogName='System';Id=2004;StartTime=$started.ToLocalTime()} -ErrorAction Stop) }
    catch { if ($_.FullyQualifiedErrorId -notlike 'NoMatchingEventsFound*') { throw '资源耗尽事件无法读取。' }; $events=@() }
    $sample = [pscustomobject]@{
        time_utc=[DateTime]::UtcNow.ToString('o'); mode=$Stage; memory_source='GetPerformanceInfo';
        available_mib=$memory.PhysicalAvailable/1MB; committed_bytes=[double]$memory.CommittedBytes;
        commit_limit_bytes=[double]$memory.CommitLimit;
        commit_headroom_bytes=[double]$memory.CommitLimit-[double]$memory.CommittedBytes;
        host_cpu_percent=$memory.CpuPercent; ollama_memory=$stats.MemUsage;
        ollama_memory_percent=[double]$stats.MemPerc.TrimEnd('%');
        ollama_cpu_percent=[double]$stats.CPUPerc.TrimEnd('%');
        ollama_running=$state.Running; ollama_oom_killed=$state.OOMKilled;
        new_resource_event_count=$events.Count
    }
    $samples.Add($sample)
    $sample|ConvertTo-Json -Compress|Add-Content -LiteralPath $outputPath -Encoding utf8
    return $sample
}

function Check-StageResources {
    $sample = Read-Sample
    Test-Resources $sample
    $others = Invoke-BoundedDocker @('--context', 'desktop-linux', 'stats', '--no-stream', '--format', '{{json .}}', 'engrag-studio-qdrant-1')
    $others | Add-Content -LiteralPath (Join-Path $reportDir 'qdrant-resources.jsonl') -Encoding utf8
    $qdrantState = Invoke-BoundedDocker @('--context','desktop-linux','inspect','engrag-studio-qdrant-1','--format','{{json .State}}') | ConvertFrom-Json
    if ($qdrantState.OOMKilled) { throw 'Qdrant发生OOM，停止新增负载。' }
    if ($isReal -and -not $qdrantState.Running) { throw 'Qdrant未运行，停止新增负载。' }
    if ($isReal -and $process) {
        $exists = Invoke-BoundedDocker @('--context','desktop-linux','ps','-aq','--filter',"name=^/$clientName$")
        if ($exists) {
            $clientStatsRaw = Invoke-BoundedDocker @('--context','desktop-linux','stats','--no-stream','--format','{{json .}}',$clientName)
            $clientStats = $clientStatsRaw | ConvertFrom-Json
            [ordered]@{time_utc=[DateTime]::UtcNow.ToString('o');stats=$clientStats} | ConvertTo-Json -Compress |
                Add-Content -LiteralPath (Join-Path $reportDir 'fastapi-e5-resources.jsonl') -Encoding utf8
            $clientState = Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName,'--format','{{json .State}}') | ConvertFrom-Json
            if ([double]$clientStats.MemPerc.TrimEnd('%') -gt 95 -or $clientState.OOMKilled) { throw 'FastAPI/E5资源阈值触发。' }
        }
    }
    return $sample
}

$context = @(Invoke-BoundedDocker @('context', 'inspect', 'desktop-linux') | ConvertFrom-Json)
if ($context[0].Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw '仅允许本机已授权Engine。' }
$before = Invoke-BoundedDocker @('--context', 'desktop-linux', 'inspect', $ollama, 'engrag-studio-qdrant-1')
$before | Set-Content -LiteralPath (Join-Path $reportDir 'containers-before.json') -Encoding utf8
$containers = @($before | ConvertFrom-Json)
$model = $containers | Where-Object Name -EQ "/$ollama"
if (-not $model.State.Running -or $model.HostConfig.Memory -ne 3GB -or $model.HostConfig.MemorySwap -ne 3GB -or $model.HostConfig.NanoCpus -ne 2000000000 -or @($model.HostConfig.PortBindings.PSObject.Properties).Count -ne 0) { throw 'Ollama状态或资源边界不符。' }
foreach ($setting in @('OLLAMA_NUM_PARALLEL=1','OLLAMA_MAX_LOADED_MODELS=1','OLLAMA_NO_CLOUD=1')) {
    if ($model.Config.Env -notcontains $setting) { throw '模型运行约束不符。' }
}
$initial = Check-StageResources
if ($initial.commit_headroom_bytes -lt 12GB -or $initial.available_mib -lt 8192) { throw '未达到准入门槛，无新增负载。' }
if ($Stage -eq 'b1') {
    $qdrant = $containers | Where-Object Name -EQ '/engrag-studio-qdrant-1'
    Assert-ProjectQdrantImage -Container $qdrant -InspectImage {
        param($imageId)
        $images = @(Invoke-BoundedDocker @('--context','desktop-linux','image','inspect',$imageId)|ConvertFrom-Json)
        if ($images.Count -ne 1) { throw '镜像身份查询结果不唯一。' }
        $images[0]
    }
    if ($qdrant.Config.Labels.'com.docker.compose.project' -ne 'engrag-studio') { throw 'Qdrant身份变化。' }
    if (-not $qdrant.State.Running) { Invoke-BoundedDocker @('--context', 'desktop-linux', 'start', $qdrant.Id) | Out-Null }
    Check-StageResources | Out-Null
}
if ($isReal) {
    $b1 = Get-Content -Raw -LiteralPath (Join-Path $projectRoot '.cache/test-results/b05-b/b1/result.json') | ConvertFrom-Json
    [xml]$b2 = Get-Content -Raw -LiteralPath (Join-Path $projectRoot '.cache/test-results/b05-b/b2/junit.xml')
    if ($b1.status -ne 'passed' -or [int]$b2.testsuites.testsuite.tests -lt 35 -or $b2.testsuites.testsuite.failures -ne '0' -or $b2.testsuites.testsuite.errors -ne '0') { throw 'B1/B2未通过，不得启动B3。' }
    if ($model.Config.Image -ne 'ollama/ollama:0.40.10@sha256:4c5b27871a3239a717048f9b93057680a51b60c8119a7016aebb57f938e25e35' -or $model.HostConfig.Privileged -or -not $model.HostConfig.ReadonlyRootfs) { throw '模型镜像或安全边界不符。' }
    $outputTokens = if ($Stage -eq 'b3-128') {128} else {64}
    [ordered]@{authorization='用户已批准2GiB临时容器及单文档索引；首轮失败后明确追加授权一次128Token同题请求，复用索引';time_utc=[DateTime]::UtcNow.ToString('o');memory_gib=2;swap_total_gib=2;cpus=2;ollama_memory_gib=3;context_tokens=2048;max_output_tokens=$outputTokens;real_rag_requests=1} |
        ConvertTo-Json | Set-Content -LiteralPath (Join-Path $reportDir 'resource-admission.json') -Encoding utf8
}
$network = if ($Stage -eq 'b2') { 'none' } else { 'engrag-studio_default' }
$memory = if ($isReal) { '2g' } else { '384m' }
$cpus = if ($isReal) { '2' } else { '1' }
$arguments = @('--context','desktop-linux','run')
if (-not $isReal) { $arguments += '--rm' }
$arguments += @('--name',$clientName,'--pull','never',
    '--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
    '--memory',$memory,'--memory-swap',$memory,'--cpus',$cpus,'--network',$network,
    '--env','PYTHONDONTWRITEBYTECODE=1','--mount',"type=bind,source=$projectRoot,target=/workspace",
    'engrag-studio-verify:py3.12.15-uv0.13.5','--offline','--no-sync')
if ($Stage -eq 'b1') { $arguments += @('python','tests/support/production_tcp_probe.py') }
if ($isReal) { $arguments += @('python','tests/support/rag_real_probe.py',$Stage) }
if ($Stage -eq 'b2') { $arguments += @('pytest','tests/integration/test_rag_answers.py','tests/unit/test_rag_prompt.py','tests/integration/test_retrieval_api.py','tests/unit/test_chat_model.py','tests/integration/test_chat_asgi.py','--capture=sys','--tb=short','-q','-p','no:cacheprovider','--basetemp','/workspace/.cache/test-results/b05-b/b2/tmp','--junitxml=/workspace/.cache/test-results/b05-b/b2/junit.xml') }
$arguments | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $reportDir 'command.json') -Encoding utf8
$process = $null
try {
    $process = Start-Process -FilePath $dockerExe -ArgumentList $arguments -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $reportDir 'client.stdout.log') -RedirectStandardError (Join-Path $reportDir 'client.stderr.log')
    while (-not $process.HasExited) {
        Check-StageResources | Out-Null
        if (([DateTime]::UtcNow - $started).TotalSeconds -gt 180) { throw '超过本批控制窗口。' }
        Start-Sleep -Seconds 2
        $process.Refresh()
    }
    $process.WaitForExit()
    $process.Refresh()
    if ($process.ExitCode -ne 0) { throw "验证退出码$($process.ExitCode)，保留现场，不追加负载。" }
    Check-StageResources | Out-Null
    Get-Content -LiteralPath (Join-Path $reportDir 'client.stdout.log')
    if ($isReal) {
        # 不再发请求，等待Ollama保活卸载并记录E5随正式服务关闭后的资源回收。
        $idleUntil = [DateTime]::UtcNow.AddSeconds(65)
        while ([DateTime]::UtcNow -lt $idleUntil) { Start-Sleep -Seconds 3; Check-StageResources | Out-Null }
        Invoke-BoundedDocker @('--context','desktop-linux','exec',$ollama,'ollama','ps') |
            Set-Content -LiteralPath (Join-Path $reportDir 'models-after-idle.txt') -Encoding utf8
        Invoke-BoundedDocker @('--context','desktop-linux','logs','--since',$started.ToString('o'),$ollama) |
            Set-Content -LiteralPath (Join-Path $reportDir 'ollama-window.log') -Encoding utf8
    }
} catch {
    $_.Exception.Message | Set-Content -LiteralPath (Join-Path $reportDir 'alarm.txt') -Encoding utf8
    if ($process -and -not $process.HasExited) {
        try { Invoke-BoundedDocker @('--context','desktop-linux','stop','--time','1',$clientName) | Out-Null }
        catch { $_.Exception.Message | Set-Content -LiteralPath (Join-Path $reportDir 'stop-failed.txt') -Encoding utf8 }
    }
    throw
} finally {
    $samples | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $reportDir 'resources.json') -Encoding utf8
    Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1') |
        Set-Content -LiteralPath (Join-Path $reportDir 'containers-after.json') -Encoding utf8
    if ($isReal) {
        Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName) |
            Set-Content -LiteralPath (Join-Path $reportDir 'verification-container.json') -Encoding utf8
    }
}
