param(
    [ValidateSet('targeted', 'regression')][string]$TestSet,
    [ValidatePattern('^[a-z0-9-]{1,64}$')][string]$ReportName,
    [string]$DockerExe
)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
if (-not $ReportName) { $ReportName = $TestSet }
$reportDir = Join-Path $projectRoot ".cache/test-results/p1-r/$ReportName"
if (Test-Path -LiteralPath $reportDir) { throw '本批已有记录，拒绝覆盖。' }
New-Item -ItemType Directory -Path $reportDir | Out-Null
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$dockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$clientName = "engrag-r1-$TestSet-$([guid]::NewGuid().ToString('N').Substring(0,6))"
$Mode = "r1-$TestSet"
$script:dockerCallId = 0
$process = $null
$samples = [Collections.Generic.List[object]]::new()
$started = [DateTimeOffset]::UtcNow
# 仅复用有界进程函数，不执行旧真实模型脚本。
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'verify-llm-asgi.ps1'), [ref]$tokens, [ref]$errors)
if ($errors) { throw '已有脚本语法无效。' }
$defs = $ast.FindAll({param($n) $n -is [Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in @('Invoke-BoundedProcess','Invoke-BoundedDocker')}, $true)
if ($defs.Count -ne 2) { throw '有界调用函数缺失。' }
foreach ($definition in $defs) { Invoke-Expression $definition.Extent.Text }
. (Join-Path $PSScriptRoot 'windows-resources.ps1')

function Read-OfflineResources {
    $raw = Get-WindowsResourceSnapshot
    $sample = [pscustomobject]@{time_utc=[DateTimeOffset]::UtcNow.ToString('o'); committed_bytes=[double]$raw.CommittedBytes; commit_headroom_bytes=[double]$raw.CommitLimit-[double]$raw.CommittedBytes; available_bytes=[double]$raw.PhysicalAvailable; host_cpu_percent=$raw.CpuPercent}
    $samples.Add($sample)
    $samples | ConvertTo-Json -Depth 4 | Set-Content -Encoding utf8 (Join-Path $reportDir 'resources.json')
    if ($sample.commit_headroom_bytes -lt 8GB -or $sample.available_bytes -lt 4GB) { throw '宿主资源低于停止阈值。' }
    $recent = @($samples | Where-Object { ([DateTimeOffset]::UtcNow - [DateTimeOffset]::Parse($_.time_utc)).TotalSeconds -le 10 })
    if ($recent.Count -gt 1 -and $sample.committed_bytes - $recent[0].committed_bytes -gt 4GB) { throw '宿主提交内存增长异常。' }
    return $sample
}

try {
    $context = @(Invoke-BoundedDocker @('context','inspect','desktop-linux') | ConvertFrom-Json)
    if ($context[0].Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw 'Docker不是已授权的本机Engine。' }
    Invoke-BoundedDocker @('--context','desktop-linux','inspect','engrag-studio-qdrant-1','engrag-studio-ollama-1') | Set-Content -Encoding utf8 (Join-Path $reportDir 'services-before.json')
    $initial = Read-OfflineResources
    if ($initial.commit_headroom_bytes -lt 12GB -or $initial.available_bytes -lt 8GB) { throw '未达到离线测试保守准入门槛。' }
    $arguments = @('--context','desktop-linux','run','--name',$clientName,'--pull','never','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','2g','--memory-swap','2g','--cpus','2','--network','none','--env','PYTHONDONTWRITEBYTECODE=1','--env','ENGRAG_LLM_MODE=disabled','--mount',"type=bind,source=$projectRoot,target=/workspace",'engrag-studio-verify:py3.12.15-uv0.13.5','--offline','--no-sync','pytest')
    if ($TestSet -eq 'targeted') { $arguments += @('tests/unit/test_rag_contract_v2.py','tests/unit/test_rag_scoring_v2.py','tests/unit/test_rag_prompt.py','tests/unit/test_rag_evaluation.py','tests/unit/test_chat_model.py','tests/integration/test_rag_answers.py','tests/integration/test_retrieval_api.py','tests/integration/test_chat_asgi.py') }
    $arguments += @('--capture=sys','--tb=short','-q','-p','no:cacheprovider','--basetemp',"/workspace/.cache/test-results/p1-r/$ReportName/tmp",'--junitxml',"/workspace/.cache/test-results/p1-r/$ReportName/junit.xml")
    $arguments | ConvertTo-Json | Set-Content -Encoding utf8 (Join-Path $reportDir 'command.json')
    $process = Start-Process -FilePath $dockerExe -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $reportDir 'stdout.log') -RedirectStandardError (Join-Path $reportDir 'stderr.log')
    while (-not $process.HasExited) {
        Read-OfflineResources | Out-Null
        if (([DateTimeOffset]::UtcNow - $started).TotalSeconds -gt 600) { throw '离线测试超过控制窗口。' }
        Start-Sleep -Seconds 2
        $process.Refresh()
    }
    $process.WaitForExit(); $process.Refresh()
    Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName) | Set-Content -Encoding utf8 (Join-Path $reportDir 'client-after.json')
    Read-OfflineResources | Out-Null
    Get-Content -LiteralPath (Join-Path $reportDir 'stdout.log')
    if ($process.ExitCode -ne 0) { throw "测试退出码$($process.ExitCode)，保留实际失败。" }
} catch {
    $_.Exception.Message | Set-Content -Encoding utf8 (Join-Path $reportDir 'failure.txt')
    if ($process -and -not $process.HasExited) {
        try { Invoke-BoundedDocker @('--context','desktop-linux','stop','--time','1',$clientName) | Out-Null }
        catch { $_.Exception.Message | Set-Content (Join-Path $reportDir 'stop-failed.txt') }
    }
    throw
} finally {
    Invoke-BoundedDocker @('--context','desktop-linux','inspect','engrag-studio-qdrant-1','engrag-studio-ollama-1') | Set-Content -Encoding utf8 (Join-Path $reportDir 'services-after.json')
}
