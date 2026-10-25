param([Parameter(Mandatory=$true)][ValidateSet('offline','prepare','pilot','observe')][string]$Mode,
    [string]$DockerExe
)
$ErrorActionPreference = 'Stop'
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$root = Join-Path $projectRoot '.cache/test-results/r2-f'
$reportDir = Join-Path $root "monitor/$Mode-$([guid]::NewGuid().ToString('N'))"
New-Item -ItemType Directory -Force -Path $reportDir | Out-Null
$Stage = $Mode
$outputPath = Join-Path $reportDir 'resources.jsonl'
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$dockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$ollama = 'engrag-studio-ollama-1'
$clientName = "engrag-r2f-$Mode-$([guid]::NewGuid().ToString('N').Substring(0,6))"
$samples = [Collections.Generic.List[object]]::new()
$started = [DateTime]::UtcNow
$script:dockerCallId = 0
$process = $null
$plan = @('01-A08-raw','02-A08-boundaries')
$issued = [Collections.Generic.List[string]]::new()
# 仅载入已有有界CLI、宿主采样和停止规则，不执行旧脚本主流程。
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
    $sample=Read-Sample
    Test-Resources $sample
    $qdrantState=Invoke-BoundedDocker @('--context','desktop-linux','inspect','engrag-studio-qdrant-1','--format','{{json .State}}')|ConvertFrom-Json
    if ($qdrantState.OOMKilled -or ($Mode -eq 'pilot' -and -not $qdrantState.Running)) { throw 'Qdrant异常，停止新增请求。' }
    $qdrantStats=Invoke-BoundedDocker @('--context','desktop-linux','stats','--no-stream','--format','{{json .}}','engrag-studio-qdrant-1')|ConvertFrom-Json
    [ordered]@{time_utc=[DateTime]::UtcNow.ToString('o');stats=$qdrantStats}|ConvertTo-Json -Compress|Add-Content -Encoding utf8 (Join-Path $reportDir 'qdrant-resources.jsonl')
    if ($process) {
        $exists=Invoke-BoundedDocker @('--context','desktop-linux','ps','-aq','--filter',"name=^/$clientName$")
        if ($exists) {
            $stats=Invoke-BoundedDocker @('--context','desktop-linux','stats','--no-stream','--format','{{json .}}',$clientName)|ConvertFrom-Json
            $state=Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName,'--format','{{json .State}}')|ConvertFrom-Json
            [ordered]@{time_utc=[DateTime]::UtcNow.ToString('o');stats=$stats}|ConvertTo-Json -Compress|Add-Content -Encoding utf8 (Join-Path $reportDir 'client-resources.jsonl')
            if ([double]$stats.MemPerc.TrimEnd('%') -gt 95 -or $state.OOMKilled) { throw '验证客户端资源阈值触发。' }
        }
    }
    return $sample
}

try {
    $context=@(Invoke-BoundedDocker @('context','inspect','desktop-linux')|ConvertFrom-Json)
    if ($context[0].Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw '不是已授权本机Engine。' }
    $before=Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1')
    $before|Set-Content -Encoding utf8 (Join-Path $reportDir 'services-before.json')
    $model=@($before|ConvertFrom-Json)|Where-Object Name -EQ "/$ollama"
    $qdrant=@($before|ConvertFrom-Json)|Where-Object Name -EQ '/engrag-studio-qdrant-1'
    $hc=$model.HostConfig
    if (-not $model.State.Running -or $hc.Memory -ne 3GB -or $hc.MemorySwap -ne 3GB -or $hc.NanoCpus -ne 2000000000 -or $hc.Privileged -or -not $hc.ReadonlyRootfs -or @($hc.PortBindings.PSObject.Properties).Count -ne 0 -or $model.Config.Image -ne 'ollama/ollama:0.40.10@sha256:4c5b27871a3239a717048f9b93057680a51b60c8119a7016aebb57f938e25e35') { throw '模型版本、资源或隔离边界变化。' }
    foreach ($item in @('OLLAMA_NUM_PARALLEL=1','OLLAMA_MAX_LOADED_MODELS=1','OLLAMA_NO_CLOUD=1')) { if ($model.Config.Env -notcontains $item) { throw '单模型/并发/禁云配置变化。' } }
    if ($Mode -eq 'pilot' -and -not $qdrant.State.Running) { throw '已发布索引服务未运行，不自动重建或启动。' }
    $initial=Check-Resources
    if ($Mode -eq 'observe') {
        $until=[DateTime]::UtcNow.AddSeconds(65)
        while ([DateTime]::UtcNow -lt $until) { Start-Sleep -Seconds 3; Check-Resources|Out-Null }
        Invoke-BoundedDocker @('--context','desktop-linux','exec',$ollama,'ollama','ps')|Set-Content -Encoding utf8 (Join-Path $reportDir 'loaded-models.txt')
    } else {
        if ($initial.commit_headroom_bytes -lt 12GB -or $initial.available_mib -lt 8192) { throw '未满足12GiB提交余量及8GiB物理可用准入，不启动客户端。' }
        $network=if ($Mode -in @('offline','prepare')) { 'none' } else { 'engrag-studio_default' }
        $memory=if ($Mode -in @('offline','prepare')) { '384m' } else { '2g' }
        if ($Mode -eq 'pilot') {
            if (-not (Test-Path -LiteralPath (Join-Path $root 'frozen-inputs.json'))) { throw '未冻结试运行配置。' }
            New-Item -ItemType Directory -Force -Path (Join-Path $root 'resource-requests'),(Join-Path $root 'resource-permits')|Out-Null
            # 整批只允许一个客户端，任何失败均保留标记而非自动重启。
            $claim=[IO.File]::Open((Join-Path $root 'host-claimed'),[IO.FileMode]::CreateNew,[IO.FileAccess]::Write,[IO.FileShare]::Read)
            $claim.Dispose()
        }
        $arguments=@('--context','desktop-linux','run','--name',$clientName,'--pull','never','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--memory',$memory,'--memory-swap',$memory,'--cpus','2','--network',$network,'--env','PYTHONDONTWRITEBYTECODE=1','--mount',"type=bind,source=$projectRoot,target=/workspace",'engrag-studio-verify:py3.12.15-uv0.13.5','--offline','--no-sync')
        if ($Mode -eq 'offline') { $arguments+=@('pytest','tests/unit/test_r2f_evidence_layout.py','tests/unit/test_r2e_experiment.py','tests/unit/test_r2b_pilot.py','tests/unit/test_rag_prompt_r2.py','tests/integration/test_rag_r2_answers.py','tests/unit/test_rag_contract_v2.py','--capture=sys','--tb=short','-q','-p','no:cacheprovider','--basetemp',"/workspace/.cache/test-results/r2-f/offline-tmp-$([guid]::NewGuid().ToString('N'))",'--junitxml',"/workspace/.cache/test-results/r2-f/monitor/$(Split-Path $reportDir -Leaf)/junit.xml") }
        elseif ($Mode -eq 'prepare') { $arguments+=@('python','tests/support/r2f_evidence_layout.py','--prepare') }
        else { $arguments+=@('python','tests/support/r2f_evidence_layout.py','--execute-approved-experiment') }
        $arguments|ConvertTo-Json|Set-Content -Encoding utf8 (Join-Path $reportDir 'command.json')
        $process=Start-Process -FilePath $dockerExe -ArgumentList $arguments -WindowStyle Hidden -PassThru -RedirectStandardOutput (Join-Path $reportDir 'stdout.log') -RedirectStandardError (Join-Path $reportDir 'stderr.log')
        while (-not $process.HasExited) {
            $sample=Check-Resources
            if ($Mode -eq 'pilot') {
                foreach ($requestPath in @(Get-ChildItem -LiteralPath (Join-Path $root 'resource-requests') -Filter '*.json')) {
                    $request=Get-Content -Raw -LiteralPath $requestPath.FullName|ConvertFrom-Json
                    if ($issued.Contains($request.run_key)) { continue }
                    if ($issued.Count -ge 2 -or $request.run_key -ne $plan[$issued.Count] -or $request.nonce -notmatch '^[0-9a-f]{32}$') { throw '超出两次预算或顺序/nonce不符。' }
                    if ($sample.commit_headroom_bytes -lt 12GB -or $sample.available_mib -lt 8192) { continue }
                    $target=Join-Path $root "resource-permits/$($request.nonce).json"
                    if (Test-Path -LiteralPath $target) { throw '资源许可已存在，拒绝重发。' }
                    $temporary="$target.tmp"
                    [ordered]@{nonce=$request.nonce;run_key=$request.run_key;allowed=$true;time_utc=[DateTime]::UtcNow.ToString('o');sample=$sample}|ConvertTo-Json -Depth 7|Set-Content -Encoding utf8 $temporary
                    Move-Item -LiteralPath $temporary -Destination $target
                    $issued.Add($request.run_key)
                }
            }
            if (([DateTime]::UtcNow-$started).TotalSeconds -gt 600) { throw '批次超过控制窗口，停止新增请求。' }
            Start-Sleep -Seconds 1
            $process.Refresh()
        }
        $process.WaitForExit();$process.Refresh()
        Invoke-BoundedDocker @('--context','desktop-linux','inspect',$clientName)|Set-Content -Encoding utf8 (Join-Path $reportDir 'client-after.json')
        Check-Resources|Out-Null
        Get-Content -LiteralPath (Join-Path $reportDir 'stdout.log')
        if ($process.ExitCode -ne 0) { throw "进程退出$($process.ExitCode)，保留失败，不自动重试。" }
    }
} catch {
    $_.Exception.Message|Set-Content -Encoding utf8 (Join-Path $reportDir 'alarm.txt')
    if ($process -and -not $process.HasExited) {
        try { Invoke-BoundedDocker @('--context','desktop-linux','stop','--time','1',$clientName)|Out-Null }
        catch { $_.Exception.Message|Set-Content (Join-Path $reportDir 'stop-failed.txt') }
    }
    throw
} finally {
    $samples|ConvertTo-Json -Depth 7|Set-Content -Encoding utf8 (Join-Path $reportDir 'resources.json')
    $issued|ConvertTo-Json|Set-Content -Encoding utf8 (Join-Path $reportDir 'issued-permits.json')
    Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1')|Set-Content -Encoding utf8 (Join-Path $reportDir 'services-after.json')
}
