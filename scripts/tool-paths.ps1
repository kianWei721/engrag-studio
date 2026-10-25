# 只解析显式参数、进程变量或已有命令；不安装工具、不修改全局PATH或Context。
function Resolve-ProjectExecutable {
    param(
        [string]$ExplicitPath,
        [string]$EnvironmentName,
        [string]$DefaultPath,
        [string]$CommandName,
        [string]$Label
    )
    $candidate = $ExplicitPath
    if (-not $candidate -and $EnvironmentName) {
        $candidate = [Environment]::GetEnvironmentVariable($EnvironmentName, 'Process')
    }
    if (-not $candidate -and $DefaultPath) { $candidate = $DefaultPath }
    if (-not $candidate -and $CommandName) {
        $command = Get-Command $CommandName -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($command) { $candidate = $command.Source }
    }
    if (-not $candidate -or -not [IO.Path]::IsPathFullyQualified($candidate) -or
        -not (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        throw "$Label 未找到；请传入存在的可执行文件绝对路径，或设置进程变量 $EnvironmentName。"
    }
    return [IO.Path]::GetFullPath($candidate)
}

function Resolve-ProjectDocker {
    param([string]$DockerExe)
    Resolve-ProjectExecutable -ExplicitPath $DockerExe -EnvironmentName 'ENGRAG_DOCKER_EXE' -CommandName 'docker.exe' -Label 'Docker'
}

function Resolve-ProjectPython {
    param([string]$PythonExe, [Parameter(Mandatory=$true)][string]$RootPath)
    Resolve-ProjectExecutable -ExplicitPath $PythonExe -EnvironmentName 'ENGRAG_PYTHON_EXE' -DefaultPath (Join-Path $RootPath 'backend/.venv/Scripts/python.exe') -Label 'Python'
}

function Resolve-ProjectUv {
    param([string]$UvExe, [Parameter(Mandatory=$true)][string]$RootPath)
    Resolve-ProjectExecutable -ExplicitPath $UvExe -EnvironmentName 'ENGRAG_UV_EXE' -DefaultPath (Join-Path $RootPath '.tools/uv/uv.exe') -Label 'uv'
}

function Assert-ProjectQdrantImage {
    param([Parameter(Mandatory=$true)]$Container, [Parameter(Mandatory=$true)][scriptblock]$InspectImage)
    $tag = 'qdrant/qdrant:v1.20.0'
    $digest = 'sha256:9bfc89f9914fc14876a88c05270685921a55b8877b254a98bcc1cc2f0a424cd2'
    $pinned = "$tag@$digest"
    if ($Container.Config.Image -notin @($tag, $pinned)) { throw 'Qdrant镜像标签不在批准范围。' }
    # 兼容既有标签容器，但必须核对实际镜像，不仅凭可变标签认定身份。
    $image = & $InspectImage $Container.Image
    if ($image.Id -ne $Container.Image -or $image.RepoDigests -notcontains "qdrant/qdrant@$digest") {
        throw 'Qdrant实际镜像digest与批准版本不符。'
    }
}
