param(
    [string]$DockerExe,
    [string]$DockerContext = 'desktop-linux',
    [switch]$RestartQdrant,
    [switch]$PrepareEmbedding,
    [switch]$Embedding,
    [switch]$LLM
)

$ErrorActionPreference = 'Stop'
$projectRoot = [System.IO.Path]::GetFullPath((Join-Path $PSScriptRoot '..'))
. (Join-Path $PSScriptRoot 'tool-paths.ps1')
$DockerExe = Resolve-ProjectDocker -DockerExe $DockerExe
$image = 'engrag-studio-verify:py3.12.15-uv0.13.5'
$network = 'engrag-studio_default'
$evidenceDirectory = Join-Path $projectRoot '.cache\test-results'
New-Item -ItemType Directory -Force -Path $evidenceDirectory | Out-Null
foreach ($directory in @('tmp-linux', 'linux-home')) {
    New-Item -ItemType Directory -Force -Path (Join-Path $projectRoot ".cache\$directory") | Out-Null
}
if (-not [System.IO.Path]::IsPathRooted($DockerExe) -or -not (Test-Path -LiteralPath $DockerExe -PathType Leaf)) {
    throw 'DockerExe 必须是已授权的可执行文件绝对路径。'
}

function Invoke-ProjectDocker {
    param([string[]]$DockerArguments)
    & $DockerExe --context $DockerContext @DockerArguments
    if ($LASTEXITCODE -ne 0) { throw "Docker 命令失败，退出码：$LASTEXITCODE" }
}

$originalProcessPath = $env:PATH
try {
    # 构建还需调用同目录的凭据助手，绝对路径不能替代其进程级 PATH。
    $env:PATH = "$(Split-Path $DockerExe);$originalProcessPath"

    # 只允许已核验的本地 Engine，不能重启远程服务后读取本机端口来制造假通过。
    $contexts = @((Invoke-ProjectDocker @('context', 'inspect', $DockerContext)) | ConvertFrom-Json)
    $endpoint = $contexts[0].Endpoints.docker.Host
    if ($endpoint -ne 'npipe:////./pipe/dockerDesktopLinuxEngine') {
        throw '当前验证入口仅允许本地 Docker Desktop Linux Engine 命名管道。'
    }
    $containerId = (Invoke-ProjectDocker @('compose', '--project-directory', $projectRoot, '--file', (Join-Path $projectRoot 'compose.yaml'), 'ps', '-q', 'qdrant') | Out-String).Trim()
    if (-not $containerId) { throw '请先使用项目 qdrant.ps1 启动 Qdrant。' }

    function Get-VerifiedContainer {
        $documents = @((Invoke-ProjectDocker @('inspect', $containerId)) | ConvertFrom-Json)
        if ($documents.Count -ne 1) { throw '容器查询结果不唯一。' }
        $document = $documents[0]
        $labels = $document.Config.Labels
        if ($document.Id -ne $containerId -or $document.Id -notmatch '^[0-9a-f]{64}$') { throw '容器完整身份不匹配。' }
        if ($labels.'com.docker.compose.project' -ne 'engrag-studio' -or $labels.'com.docker.compose.service' -ne 'qdrant') { throw '不是当前项目的 Qdrant 服务。' }
        $labelRoot = [System.IO.Path]::GetFullPath($labels.'com.docker.compose.project.working_dir').TrimEnd('\', '/')
        if ($labelRoot -ne $projectRoot.TrimEnd('\', '/')) { throw 'Compose 工作目录不是当前项目。' }
        Assert-ProjectQdrantImage -Container $document -InspectImage {
            param($imageId)
            $images = @((Invoke-ProjectDocker @('image', 'inspect', $imageId)) | ConvertFrom-Json)
            if ($images.Count -ne 1) { throw '镜像身份查询结果不唯一。' }
            $images[0]
        }
        if (-not $document.State.Running) { throw 'Qdrant 运行状态不匹配。' }
        $ports = @($document.NetworkSettings.Ports.'6333/tcp')
        if ($ports.Count -ne 1 -or $ports[0].HostIp -ne '127.0.0.1' -or $ports[0].HostPort -ne '6333') { throw 'Qdrant 端口不是批准的回环发布。' }
        $storage = @($document.Mounts | Where-Object Destination -EQ '/qdrant/storage')
        if ($storage.Count -ne 1 -or $storage[0].Type -ne 'volume' -or $storage[0].Name -ne 'engrag-studio_qdrant_data' -or -not $storage[0].RW) { throw 'Qdrant 命名卷不匹配。' }
        $address = $document.NetworkSettings.Networks.$network.IPAddress
        if (-not $address -or $address -notmatch '^\d{1,3}(\.\d{1,3}){3}$') { throw '项目网络中没有有效容器地址。' }
        return $document
    }

    $beforeContainer = Get-VerifiedContainer
    function Get-VerifiedOllama {
        $ollamaId = (Invoke-ProjectDocker @('compose', '--project-directory', $projectRoot, '-f', (Join-Path $projectRoot 'compose.yaml'), '-f', (Join-Path $projectRoot 'compose.ollama.yaml'), '--profile', 'llm', 'ps', '-q', 'ollama') | Out-String).Trim()
        if (-not $ollamaId) { throw '真实LLM验证需要明确准备项目Ollama容器。' }
        $info = @((Invoke-ProjectDocker @('inspect', $ollamaId)) | ConvertFrom-Json)[0]
        if (-not $info.State.Running -or $info.Config.Labels.'com.docker.compose.project' -ne 'engrag-studio' -or $info.Config.Labels.'com.docker.compose.service' -ne 'ollama') { throw '模型容器身份不匹配。' }
        $owner = [IO.Path]::GetFullPath($info.Config.Labels.'com.docker.compose.project.working_dir').TrimEnd('\','/')
        if ($owner -ne $projectRoot.TrimEnd('\','/')) { throw '模型容器不属于当前项目。' }
        if ($info.Config.Image -ne 'ollama/ollama:0.40.10@sha256:4c5b27871a3239a717048f9b93057680a51b60c8119a7016aebb57f938e25e35') { throw '模型服务镜像未固定。' }
        if (@($info.HostConfig.PortBindings.PSObject.Properties).Count -ne 0 -or -not $info.HostConfig.ReadonlyRootfs -or $info.HostConfig.Memory -ne 3221225472 -or $info.HostConfig.NanoCpus -ne 2000000000) { throw '模型服务端口或资源边界不符。' }
        $mounts = @($info.Mounts | Where-Object Destination -EQ '/root/.ollama')
        if ($mounts.Count -ne 1 -or $mounts[0].Type -ne 'bind' -or [IO.Path]::GetFullPath($mounts[0].Source) -ne (Join-Path $projectRoot '.cache\ollama')) { throw '模型缓存不属于本项目。' }
        $manifest = Get-Content -LiteralPath (Join-Path $projectRoot '.cache\test-results\ollama-model.json') -Raw | ConvertFrom-Json
        if ($manifest.status -ne 'ready' -or $manifest.model_info.digest -notmatch '^[0-9a-f]{64}$') { throw '模型准备结果未确认。' }
        return $manifest.model_info.digest
    }
    function Invoke-LinuxCommand {
        param([string[]]$ContainerCommand)
        $target = Get-VerifiedContainer
        # 直接使用已核对容器的项目网络 IP，将 SDK 被测服务绑定到同一容器。
        $targetUrl = "http://$($target.NetworkSettings.Networks.$network.IPAddress):6333"
        $runArguments = @(
            'run', '--rm', '--read-only', '--cap-drop', 'ALL', '--security-opt', 'no-new-privileges',
            '--network', $network,
            '--mount', "type=bind,source=$projectRoot,target=/workspace",
            '--env', "ENGRAG_TEST_QDRANT_URL=$targetUrl"
        )
        if ($LLM) {
            $modelDigest = Get-VerifiedOllama
            $runArguments += @('--env', 'ENGRAG_TEST_OLLAMA_URL=http://engrag-ollama:11434', '--env', "ENGRAG_TEST_OLLAMA_DIGEST=$modelDigest")
        }
        $runArguments += @($image) + $ContainerCommand
        Invoke-ProjectDocker $runArguments
    }

    $lockPath = Join-Path $projectRoot 'backend\uv.lock'
    $lockHash = (Get-FileHash -LiteralPath $lockPath -Algorithm SHA256).Hash
    Invoke-ProjectDocker @('build', '--file', (Join-Path $projectRoot 'backend\Dockerfile.verify'), '--tag', $image, (Join-Path $projectRoot 'backend'))
    $controller = [ordered]@{
        status = 'running'; docker_context = $DockerContext; endpoint = $endpoint
        container_id = $containerId; volume = 'engrag-studio_qdrant_data'
        container_started_at_before = $beforeContainer.State.StartedAt
        restart_requested = [bool]$RestartQdrant; cleanup = 'not_seeded'
        started_at_utc = [DateTime]::UtcNow.ToString('o')
    }
    $runId = [guid]::NewGuid().ToString()
    $controller.run_id = $runId
    $seeded = $false
    $failure = $null
    try {
        # Windows 绑定目录不依赖匿名临时文件的 fd 捕获，改用内存中的 Python 输出捕获。
        if ($PrepareEmbedding) {
            Invoke-LinuxCommand @('python', '-m', 'engrag.adapters.embedding.prepare')
        }
        $pytestArguments = @('python', '-m', 'pytest', '--capture=sys', '--run-qdrant', '--basetemp', '/workspace/.cache/pytest-linux', '--junitxml', '/workspace/.cache/test-results/pytest-linux.xml')
        if ($Embedding) { $pytestArguments += '--run-embedding' }
        if ($LLM) { $pytestArguments += '--run-llm' }
        Invoke-LinuxCommand $pytestArguments
        if ($RestartQdrant) {
            Invoke-LinuxCommand @('python', 'tests/support/vector_persistence.py', '--phase', 'seed', '--run-id', $runId)
            $seeded = $true
            $controller.cleanup = 'pending'
            $beforeRestart = Get-VerifiedContainer
            Invoke-ProjectDocker @('restart', $containerId)
            $deadline = [DateTime]::UtcNow.AddSeconds(30)
            $ready = $false
            do {
                try {
                    $response = Invoke-WebRequest -Uri 'http://127.0.0.1:6333/readyz' -TimeoutSec 1 -SkipHttpErrorCheck
                    $ready = $response.StatusCode -eq 200
                }
                catch { $ready = $false }
                if (-not $ready) { Start-Sleep -Milliseconds 250 }
            } while (-not $ready -and [DateTime]::UtcNow -lt $deadline)
            if (-not $ready) { throw 'Qdrant 重启后 30 秒内未就绪。' }
            $afterRestart = Get-VerifiedContainer
            if ($afterRestart.State.StartedAt -eq $beforeRestart.State.StartedAt) { throw '容器启动时间未改变，不能证明发生重启。' }
            $controller.container_started_at_after = $afterRestart.State.StartedAt
            Invoke-LinuxCommand @('python', 'tests/support/vector_persistence.py', '--phase', 'verify', '--run-id', $runId)
            $controller.status = 'passed'
        }
        else { $controller.status = 'tests_only_passed_restart_not_requested' }
        if ((Get-FileHash -LiteralPath $lockPath -Algorithm SHA256).Hash -ne $lockHash) { throw 'Linux 验证改写了依赖锁文件。' }
    }
    catch {
        $failure = $_
        $controller.status = 'failed'
        $controller.error = $_.Exception.Message
    }
    finally {
        if ($seeded) {
            try {
                Invoke-LinuxCommand @('python', 'tests/support/vector_persistence.py', '--phase', 'cleanup', '--run-id', $runId)
                $controller.cleanup = 'completed'
            }
            catch {
                $controller.cleanup = 'failed'
                $controller.status = 'failed'
                if (-not $failure) { $failure = $_ }
            }
        }
        $controller.finished_at_utc = [DateTime]::UtcNow.ToString('o')
        $controller | ConvertTo-Json -Depth 20 | Set-Content -LiteralPath (Join-Path $evidenceDirectory 'linux-persistence-controller.json') -Encoding utf8
    }
    if ($failure) { throw $failure }
}
finally {
    $env:PATH = $originalProcessPath
}
