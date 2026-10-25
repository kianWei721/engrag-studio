param([string]$DockerExe, [string]$PythonExe, [string]$DockerContext = 'desktop-linux')

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$projectRoot = [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
$DockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$PythonExe = Resolve-ProjectPython -PythonExe $PythonExe -RootPath $projectRoot
$runId = [guid]::NewGuid().ToString('N')
$reportDir = Join-Path $projectRoot ".cache/baseline-validation/$runId"
$checkout = Join-Path $reportDir 'checkout'
$image = "engrag-studio-baseline-verify:$runId"
$originalPath = $env:PATH

function Invoke-BaselineDocker {
    param([string[]]$Arguments)
    & $DockerExe --context $DockerContext @Arguments
    if ($LASTEXITCODE -ne 0) { throw "验证Docker命令失败，退出码$LASTEXITCODE；记录保留，不自动换路径。" }
}

try {
    $env:PATH = "$(Split-Path $DockerExe);$originalPath"
    $context = @(Invoke-BaselineDocker @('context','inspect',$DockerContext)|ConvertFrom-Json)[0]
    if ($context.Endpoints.docker.Host -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') { throw '仅使用已授权本机Docker Desktop Linux Engine。' }
    & $PythonExe -B (Join-Path $PSScriptRoot 'baseline_snapshot.py') --repo $projectRoot --destination $checkout
    if ($LASTEXITCODE -ne 0) { throw '干净目录建立失败，未运行安装或测试。' }
    $lockBefore = (Get-FileHash (Join-Path $checkout 'backend/uv.lock') -Algorithm SHA256).Hash
    # 新目录仅创建本次安装需要的空目录；不挂载原项目缓存、服务网络或Docker socket。
    foreach ($part in @('tmp-linux','linux-home')) { New-Item -ItemType Directory -Path (Join-Path $checkout ".cache/$part") -Force|Out-Null }
    Invoke-BaselineDocker @('build','--pull=false','--file',(Join-Path $checkout 'backend/Dockerfile.verify'),'--tag',$image,(Join-Path $checkout 'backend')) 2>&1 |
        Tee-Object -FilePath (Join-Path $reportDir 'build.log')
    $common = @('run','--pull','never','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--memory','1g','--memory-swap','1g','--cpus','2','--mount',"type=bind,source=$checkout,target=/workspace")
    # 安装阶段允许下载锁定依赖；测试阶段断网且禁止uv重新安装。
    $install = $common + @('--name',"engrag-baseline-install-$runId",'--entrypoint','uv',$image,'--no-config','sync','--locked','--group','dev')
    $install|ConvertTo-Json|Set-Content (Join-Path $reportDir 'install-command.json') -Encoding utf8
    Invoke-BaselineDocker $install 2>&1|Tee-Object -FilePath (Join-Path $reportDir 'install.log')
    foreach ($operation in @(
        @('ruff-check',@('ruff','check','.')),
        @('ruff-format',@('ruff','format','--check','.')),
        @('pytest',@('pytest','--capture=sys','-p','no:cacheprovider','--basetemp','/workspace/.cache/pytest-default','--junitxml','/workspace/.cache/default-junit.xml'))
    )) {
        $name=$operation[0]
        $command=$common+@('--name',"engrag-baseline-$name-$runId",'--network','none',$image,'--offline','--no-sync')+$operation[1]
        $command|ConvertTo-Json|Set-Content (Join-Path $reportDir "$name-command.json") -Encoding utf8
        Invoke-BaselineDocker $command 2>&1|Tee-Object -FilePath (Join-Path $reportDir "$name.log")
    }
    if ((Get-FileHash (Join-Path $checkout 'backend/uv.lock') -Algorithm SHA256).Hash -ne $lockBefore) { throw '安装或测试改写了锁文件。' }
    [ordered]@{status='passed';run_id=$runId;checkout=$checkout;lock_sha256=$lockBefore;history_cache_mounted=$false;test_network='none';real_model_requests=0;git_writes=$false}|ConvertTo-Json|Set-Content (Join-Path $reportDir 'result.json') -Encoding utf8
    "基线验证通过：$reportDir"
} catch {
    if (Test-Path -LiteralPath $reportDir) { $_.Exception.Message|Set-Content (Join-Path $reportDir 'failure.txt') -Encoding utf8 }
    throw
} finally {
    $env:PATH=$originalPath
}
