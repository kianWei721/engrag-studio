$ErrorActionPreference='Stop'
$projectRoot=[IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$errors=$null;$tokens=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile((Join-Path $PSScriptRoot 'verify-llm-asgi.ps1'),[ref]$tokens,[ref]$errors)
if($errors){throw '资源规则语法无效'}
$definitions=$ast.FindAll({param($node)$node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq 'Test-Resources'},$true)
if($definitions.Count -ne 1){throw '资源规则定义不唯一'}
# 仅载入判断函数，不运行Docker或历史模型探针。
Invoke-Expression $definitions[0].Extent.Text
$results=[Collections.Generic.List[object]]::new()
function Check-Rule([string]$Name,[hashtable]$Overrides,[bool]$ExpectedStop){
    $sample=[pscustomobject]@{time_utc=[DateTime]::UtcNow.ToString('o');committed_bytes=32GB;commit_headroom_bytes=30GB;available_mib=10000;ollama_memory_percent=50;ollama_running=$true;ollama_oom_killed=$false;new_resource_event_count=0}
    foreach($key in $Overrides.Keys){$sample.$key=$Overrides[$key]}
    $script:samples=[Collections.Generic.List[object]]::new()
    $script:samples.Add([pscustomobject]@{time_utc=[DateTime]::UtcNow.AddSeconds(-5).ToString('o');committed_bytes=32GB})
    $script:samples.Add($sample)
    $stopped=$false
    try{Test-Resources $sample}catch{
        if($_.Exception.Message -ne '资源停止阈值触发，不再新增负载；保存现场。'){throw}
        $stopped=$true
    }
    if($stopped -ne $ExpectedStop){throw "资源规则未按预期处理：$Name"}
    $results.Add([pscustomobject]@{name=$Name;passed=$true;stopped=$stopped})
}
Check-Rule 'healthy_baseline' @{} $false
Check-Rule 'utc_growth_5gib_in_5seconds' @{committed_bytes=37GB} $true
Check-Rule 'utc_growth_3gib_in_5seconds' @{committed_bytes=35GB} $false
Check-Rule 'headroom_below_8gib' @{commit_headroom_bytes=7GB} $true
Check-Rule 'physical_below_4gib' @{available_mib=3072} $true
Check-Rule 'model_memory_above_95percent' @{ollama_memory_percent=96} $true
Check-Rule 'model_oom' @{ollama_oom_killed=$true} $true
Check-Rule 'new_event_2004' @{new_resource_event_count=1} $true
# 每次合成回归写入独立目录，避免覆盖任何历史实验记录。
$outputDirectory=Join-Path $projectRoot ('.cache/test-results/resource-guard/'+[guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $outputDirectory|Out-Null
$output=Join-Path $outputDirectory 'report.json'
[ordered]@{status='passed';passed=$results.Count;failed=0;skipped=0;synthetic_only=$true;large_memory_allocation=$false;cases=$results}|ConvertTo-Json -Depth 6|Set-Content -Encoding utf8 $output
Get-Content -LiteralPath $output
