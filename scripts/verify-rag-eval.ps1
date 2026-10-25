param([ValidateSet('c1','prepare','c2','c3a','c3b','c3c','c3d','c3d_resume','c3e','regression')][string]$Batch,
    [string]$DockerExe
)
$ErrorActionPreference='Stop'
$projectRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$root=Join-Path $projectRoot '.cache/test-results/b05-c'
$reportDir=Join-Path $root $Batch
New-Item -ItemType Directory -Force -Path $reportDir|Out-Null
$Stage=$Batch
$Mode=$Batch
$isReal=$Batch -notin @('c1','regression')
$outputPath=Join-Path $reportDir "$Batch-resources.jsonl"
if(Test-Path -LiteralPath $outputPath){throw '本批已有执行记录，禁止覆盖或自动重跑。'}
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$dockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$ollama='engrag-studio-ollama-1'
$clientName="engrag-b05c-$Batch-client-$([guid]::NewGuid().ToString('N').Substring(0,6))"
$started=[DateTime]::UtcNow
$samples=[Collections.Generic.List[object]]::new()
$script:dockerCallId=0
$process=$null
# 仅载入既有有界CLI与停止规则，不执行历史探针主流程。
foreach($entry in @(@('verify-llm-asgi.ps1',@('Invoke-BoundedProcess','Invoke-BoundedDocker','Test-Resources')),@('verify-rag.ps1',@('Read-Sample','Check-StageResources')))){
    $errors=$null;$tokens=$null
    $ast=[System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot $entry[0]),[ref]$tokens,[ref]$errors)
    if($errors){throw '既有资源脚本语法无效。'}
    $names=$entry[1]
    $defs=$ast.FindAll({param($n)$n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -in $names},$true)
    if($defs.Count -ne $names.Count){throw '资源保护函数缺失。'}
    foreach($definition in $defs){Invoke-Expression $definition.Extent.Text}
}
. (Join-Path $PSScriptRoot 'windows-resources.ps1')
$context=@(Invoke-BoundedDocker @('context','inspect','desktop-linux')|ConvertFrom-Json)
if($context[0].Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine'){throw '不是本机已授权Engine。'}
$before=Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1')
$before|Set-Content -Encoding utf8 (Join-Path $reportDir 'containers-before.json')
$model=@($before|ConvertFrom-Json)|Where-Object Name -EQ "/$ollama"
if(-not $model.State.Running -or $model.HostConfig.Memory -ne 3GB -or $model.HostConfig.MemorySwap -ne 3GB -or $model.HostConfig.NanoCpus -ne 2000000000 -or @($model.HostConfig.PortBindings.PSObject.Properties).Count -ne 0){throw '模型容器边界变化。'}
foreach($item in @('OLLAMA_NUM_PARALLEL=1','OLLAMA_MAX_LOADED_MODELS=1','OLLAMA_NO_CLOUD=1')){if($model.Config.Env -notcontains $item){throw '单模型/单并发/禁云约束不符。'}}
$initial=Check-StageResources
if($initial.commit_headroom_bytes -lt 12GB -or $initial.available_mib -lt 8192){throw '未达到批次保守准入门槛。'}
if($isReal){
    [xml]$c1=Get-Content -Raw -LiteralPath (Join-Path $root 'c1/junit.xml')
    if([int]$c1.testsuites.testsuite.tests -lt 8 -or $c1.testsuites.testsuite.failures -ne '0' -or $c1.testsuites.testsuite.errors -ne '0'){throw 'C1未通过。'}
    if($Batch -like 'c3*'){
        $pilot=Get-Content -Raw -LiteralPath (Join-Path $root 'c2/result.json')|ConvertFrom-Json
        if($pilot.executed.Count -ne 2){throw 'C2两题尚未完成。'}
        foreach($id in $pilot.executed){
            $row=Get-Content -Raw -LiteralPath (Join-Path $root "cases/$id.json")|ConvertFrom-Json
            if($row.model_call_count -gt 1 -or $row.secret_leak_detected -or $row.result_status -eq 'harness_failed'){throw 'C2运行边界未通过。'}
            foreach($call in $row.provider){if(-not $call.stream_complete -or $call.capture_limit_exceeded -or $call.request.think -ne $false -or $call.request.options.num_ctx -ne 2048 -or $call.request.options.num_predict -ne 256 -or $row.thinking_characters -ne 0){throw 'C2协议观测/非思考配置未验证。'}}
        }
    }
}
$network=if($Batch -in @('c1','regression')){'none'}else{'engrag-studio_default'}
$memory=if($Batch -eq 'c1'){'384m'}else{'2g'}
$arguments=@('--context','desktop-linux','run','--name',$clientName,'--pull','never','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--memory',$memory,'--memory-swap',$memory,'--cpus','2','--network',$network,'--env','PYTHONDONTWRITEBYTECODE=1','--mount',"type=bind,source=$projectRoot,target=/workspace",'engrag-studio-verify:py3.12.15-uv0.13.5','--offline','--no-sync')
if($Batch -eq 'c1'){$arguments+=@('pytest','tests/unit/test_rag_evaluation.py','tests/unit/test_chat_model.py','--capture=sys','--tb=short','-q','-p','no:cacheprovider',"--junitxml=/workspace/.cache/test-results/b05-c/c1/junit.xml")}
elseif($Batch -eq 'regression'){$arguments+=@('pytest','--capture=sys','--tb=short','-q','-p','no:cacheprovider','--basetemp','/workspace/.cache/test-results/b05-c/regression/tmp','--junitxml=/workspace/.cache/test-results/b05-c/regression/junit.xml')}
else{$arguments+=@('python','tests/support/run_rag_eval.py',$Batch)}
$arguments|ConvertTo-Json|Set-Content -Encoding utf8 (Join-Path $reportDir 'command.json')
$lastPermit=$null
New-Item -ItemType Directory -Force -Path (Join-Path $reportDir 'resource-requests'),(Join-Path $reportDir 'resource-permits')|Out-Null
try{
    $process=Start-Process -FilePath $dockerExe -ArgumentList $arguments -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $reportDir 'client.stdout.log') -RedirectStandardError (Join-Path $reportDir 'client.stderr.log')
    while(-not $process.HasExited){
        $sample=Check-StageResources
        foreach($requestPath in @(Get-ChildItem -LiteralPath (Join-Path $reportDir 'resource-requests') -Filter '*.json')){
            $request=Get-Content -Raw -LiteralPath $requestPath.FullName|ConvertFrom-Json
            if($request.nonce -ne $lastPermit){
                if($request.nonce -notmatch '^[0-9a-f]{32}$'){throw '资源许可身份不合法。'}
                if($sample.commit_headroom_bytes -lt 12GB -or $sample.available_mib -lt 8192){throw '下一题不满足准入门槛，不再发送模型请求。'}
                $target=Join-Path $reportDir "resource-permits/$($request.nonce).json"
                if(Test-Path -LiteralPath $target){continue}
                $temporary="$target.tmp"
                [ordered]@{nonce=$request.nonce;case_id=$request.case_id;allowed=$true;time_utc=[DateTime]::UtcNow.ToString('o');sample=$sample}|ConvertTo-Json -Depth 7|Set-Content -Encoding utf8 $temporary
                Move-Item -LiteralPath $temporary -Destination $target
                $lastPermit=$request.nonce
            }
        }
        if(([DateTime]::UtcNow-$started).TotalSeconds -gt 600){throw '批次超过控制窗口，不新增负载。'}
        Start-Sleep -Seconds 1
        $process.Refresh()
    }
    $process.WaitForExit();$process.Refresh()
    if($process.ExitCode -ne 0){throw "批次退出码$($process.ExitCode)，保留失败，无自动重跑。"}
    Check-StageResources|Out-Null
    Get-Content -LiteralPath (Join-Path $reportDir 'client.stdout.log')
    if($Batch -in @('c2','c3e')){
        $until=[DateTime]::UtcNow.AddSeconds(65)
        while([DateTime]::UtcNow -lt $until){Start-Sleep -Seconds 3;Check-StageResources|Out-Null}
    }
    if($isReal){Invoke-BoundedDocker @('--context','desktop-linux','exec',$ollama,'ollama','ps')|Set-Content -Encoding utf8 (Join-Path $reportDir 'loaded-models-after-batch.txt')}
}catch{
    $_.Exception.Message|Set-Content -Encoding utf8 (Join-Path $reportDir 'alarm.txt')
    if($process -and -not $process.HasExited){try{Invoke-BoundedDocker @('--context','desktop-linux','stop','--time','1',$clientName)|Out-Null}catch{$_|Out-String|Set-Content (Join-Path $reportDir 'stop-failed.txt')}}
    throw
}finally{
    $samples|ConvertTo-Json -Depth 8|Set-Content -Encoding utf8 (Join-Path $reportDir 'resources.json')
    Invoke-BoundedDocker @('--context','desktop-linux','inspect',$ollama,'engrag-studio-qdrant-1',$clientName)|Set-Content -Encoding utf8 (Join-Path $reportDir 'containers-after.json')
}
