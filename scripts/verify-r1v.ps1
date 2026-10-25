param(
    [ValidateSet('V01','V02','V03','V04')][string]$Case,
    [switch]$ObserveOnly,
    [string]$DockerExe
)
$ErrorActionPreference = 'Stop'
if (-not $ObserveOnly -and -not $Case) { throw '必须指定唯一场景。' }
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$root = Join-Path $projectRoot '.cache/test-results/r1-v'
$label = if ($ObserveOnly) { 'observe' } else { $Case }
$reportDir = Join-Path $root "monitor/$label-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
$Mode = $label
$Stage = $label
$outputPath = Join-Path $reportDir 'resources.jsonl'
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$dockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$ollama = 'engrag-studio-ollama-1'
$clientName = "engrag-r1v-$($label.ToLower())-$([guid]::NewGuid().ToString('N').Substring(0,6))"
$samples = [Collections.Generic.List[object]]::new()
$started = [DateTime]::UtcNow
$script:dockerCallId = 0
$process = $null
# 仅读取已有函数定义，绝不执行旧批次主流程。
foreach ($entry in @(@('verify-llm-asgi.ps1',@('Invoke-BoundedProcess','Invoke-BoundedDocker','Test-Resources')),@('verify-rag.ps1',@('Read-Sample')))) {
    $tokens=$null; $errors=$null
    $ast=[Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot $entry[0]),[ref]$tokens,[ref]$errors)
    if ($errors) { throw '已有资源脚本语法无效。' }
    $names=$entry[1]
    $defs=$ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $names},$true)
    if ($defs.Count -ne $names.Count) { throw '资源保护函数缺失。' }
    foreach ($definition in $defs) { Invoke-Expression $definition.Extent.Text }
}
. (Join-Path $PSScriptRoot 'windows-resources.ps1')

function Check-Resources {
    $sample = Read-Sample
    Test-Resources $sample
    if ($process) {
        $exists = Invoke-BoundedDocker @('--context','desktop-linux','ps','-aq','--filter',"name=^/$clientName$")
        if ($exists) {
            $stats = Invoke-BoundedDocker @('--context','desktop-linux','stats','--no-stream','--format','{{json .}}',$clientName) | ConvertFrom-Json
            $state = Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName,'--format','{{json .State}}') | ConvertFrom-Json
            [ordered]@{time_utc=[DateTime]::UtcNow.ToString('o');stats=$stats} | ConvertTo-Json -Compress | Add-Content -Encoding utf8 (Join-Path $reportDir 'client-resources.jsonl')
            if ([double]$stats.MemPerc.TrimEnd('%') -gt 95 -or $state.OOMKilled) { throw '验证客户端资源阈值触发。' }
        }
    }
    return $sample
}

try {
    $context=@(Invoke-BoundedDocker @('context','inspect','desktop-linux')|ConvertFrom-Json)
    if ($context[0].Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw '不是已授权的本机Engine。' }
    $before = Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1')
    $before | Set-Content -Encoding utf8 (Join-Path $reportDir 'services-before.json')
    $model = @($before|ConvertFrom-Json)|Where-Object Name -EQ "/$ollama"
    $hostConfig = $model.HostConfig
    if (-not $model.State.Running -or $hostConfig.Memory -ne 3GB -or $hostConfig.MemorySwap -ne 3GB -or $hostConfig.NanoCpus -ne 2000000000 -or $hostConfig.Privileged -or -not $hostConfig.ReadonlyRootfs -or @($hostConfig.PortBindings.PSObject.Properties).Count -ne 0 -or $model.Config.Image -ne 'ollama/ollama:0.40.10@sha256:4c5b27871a3239a717048f9b93057680a51b60c8119a7016aebb57f938e25e35') { throw '模型版本、资源或隔离边界变化。' }
    foreach ($item in @('OLLAMA_NUM_PARALLEL=1','OLLAMA_MAX_LOADED_MODELS=1','OLLAMA_NO_CLOUD=1')) { if ($model.Config.Env -notcontains $item) { throw '单模型/单并发/禁云配置变化。' } }
    $initial = Check-Resources
    if ($ObserveOnly) {
        $until = [DateTime]::UtcNow.AddSeconds(65)
        while ([DateTime]::UtcNow -lt $until) { Start-Sleep -Seconds 3; Check-Resources | Out-Null }
        Invoke-BoundedDocker @('--context','desktop-linux','exec',$ollama,'ollama','ps') | Set-Content -Encoding utf8 (Join-Path $reportDir 'loaded-models.txt')
    } else {
        if ($initial.commit_headroom_bytes -lt 12GB -or $initial.available_mib -lt 8192) { throw '未满足12GiB提交余量及8GiB物理可用的准入条件，不启动客户端。' }
        $caseDir = Join-Path $root $Case
        New-Item -ItemType Directory -Force -Path $caseDir | Out-Null
        # 独占认领场景；即便后续失败也不会自动重跑。
        $claim = [IO.File]::Open((Join-Path $caseDir 'host-claimed'),[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
        $claim.Dispose()
        $arguments = @('--context','desktop-linux','run','--name',$clientName,'--pull','never','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','384m','--memory-swap','384m','--cpus','2','--network','engrag-studio_default','--env','PYTHONDONTWRITEBYTECODE=1','--mount',"type=bind,source=$projectRoot,target=/workspace",'engrag-studio-verify:py3.12.15-uv0.13.5','--offline','--no-sync','python','tests/support/r1v_probe.py','--case',$Case)
        $arguments | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $reportDir 'command.json')
        $process = Start-Process -FilePath $dockerExe -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $reportDir 'stdout.log') -RedirectStandardError (Join-Path $reportDir 'stderr.log')
        while (-not $process.HasExited) {
            Check-Resources | Out-Null
            if (([DateTime]::UtcNow-$started).TotalSeconds -gt 180) { throw '场景超过控制窗口。' }
            Start-Sleep -Seconds 1
            $process.Refresh()
        }
        $process.WaitForExit(); $process.Refresh()
        Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName) | Set-Content -Encoding utf8 (Join-Path $reportDir 'client-after.json')
        Check-Resources | Out-Null
        Get-Content -LiteralPath (Join-Path $reportDir 'stdout.log')
        if ($process.ExitCode -ne 0) { throw "验证进程退出$($process.ExitCode)，保留现场，不自动重试。" }
    }
} catch {
    $_.Exception.Message | Set-Content -Encoding utf8 (Join-Path $reportDir 'alarm.txt')
    if ($process -and -not $process.HasExited) {
        try { Invoke-BoundedDocker @('--context','desktop-linux','stop','--time','1',$clientName) | Out-Null }
        catch { $_.Exception.Message | Set-Content (Join-Path $reportDir 'stop-failed.txt') }
    }
    throw
} finally {
    $samples | ConvertTo-Json -Depth 7 | Set-Content -Encoding utf8 (Join-Path $reportDir 'resources.json')
    Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1') | Set-Content -Encoding utf8 (Join-Path $reportDir 'services-after.json')
}
