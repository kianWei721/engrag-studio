# EngRAG Studio

**RAG engineering preview: versioned knowledge, evidence-backed answers, and reproducible evaluation.**

[架构](docs/architecture.md) · [阶段验收](tasks/phase-01.md) · [路线图](tasks/roadmap.md)

| 验收维度 | README 记录的状态（2026-10-25 基线） |
| --- | --- |
| 文档接入、版本与索引 | P1 本地工程闭环已实现 |
| 默认工程回归 | 588 通过、0 失败、14 跳过（独立目录；非本次重新运行） |
| 真实问答质量 | 尚未通过最终验收 |
| 真实干净克隆与远程 CI | 尚未验证（见阶段说明） |
| 部署边界 | 本地单操作者预览，不是生产多租户系统 |

面向 Java/Python 研发团队的 RAG 与智能研发 Agent 工程实践项目。采用模块化单体，逐步交付知识库、带引用问答、有限工作流、只读研发分析和效果评测。

当前已实现 **P1本地工程闭环**：安全文档接入、不可变版本、真实E5索引、Dense Retrieval、Ollama问答及服务端引用构建。R1契约与来源保护已交付；R2-F实验执行通过，但回答事实与完整性仍未通过最终质量验收。引用合法、HTTP成功和检索命中均不代表答案正确。

截至2026-10-25，P1本地工程基线整理已验收：从不含历史缓存的独立目录安装并执行默认回归，588通过、0失败、14跳过。真实Git干净克隆尚未验证，远程GitHub Actions尚未运行。首次Git暂存、提交和推送尚未获批；当前只整理许可证、文档与候选清单。

R2-F尚未证明严格回答质量改善；R2-G模型能力实验尚未执行，本轮不下载4B或运行真实LLM。R3与P2尚未启动，不继续剩余36次Prompt实验。实际记录及边界见[阶段说明](tasks/phase-01.md)，已知的派生报告覆盖例外见[历史异常记录](tasks/phase-01.md#历史异常记录)。

## 默认工程验证

默认回归不要求Ollama、Qdrant服务、模型权重或历史实验缓存，也不依赖付费API。安装锁定依赖需要网络；安装完成后测试可离线运行。

Windows已准备项目Python及Docker Desktop后执行：

```powershell
.\scripts\verify-baseline.ps1 -DockerExe (Get-Command docker.exe).Source
```

Docker未加入PATH时，使用`-DockerExe`传入已安装CLI的绝对路径；宿主Python可通过`-PythonExe`指定。Docker/Python/uv还可使用当前进程的`ENGRAG_DOCKER_EXE`、`ENGRAG_PYTHON_EXE`、`ENGRAG_UV_EXE`覆盖路径；不修改全局PATH或Context。Python默认来自`backend/.venv`，uv默认来自`.tools/uv`，首次准备方法见下文。

该入口只按Git候选清单复制源码到新的`.cache/baseline-validation/<run>/checkout`，不暂存、提交。它拒绝原`.cache`、已知权重格式、真实`.env`、运行数据库及其复合后缀备份；未知二进制也会停止导出，需人工确认公开资产后再处理。有限格式扫描不能替代候选内容的人工审查。验证从固定镜像重建环境，在新目录实际执行`uv sync --locked --group dev`，随后断网运行Ruff及默认pytest。日志、JUnit、文件哈希和敏感格式命中位置保留在本次验证目录，不覆盖既有结果。

Linux本机或CI也可从仓库根目录执行：

```bash
cd backend
uv sync --locked --group dev
uv run --locked --offline --no-sync ruff check .
uv run --locked --offline --no-sync ruff format --check .
uv run --locked --offline --no-sync pytest
```

Python固定3.12.15，uv固定0.13.5；`.github/workflows/ci.yml`固定验证容器与checkout提交，只读仓库权限，不启用真实服务测试。新增工作流尚需推送后才能取得GitHub运行结果，本地通过不冒充远程CI通过。

历史审计与默认产品回归分开：

```bash
cd backend
uv run --locked --offline --no-sync pytest tests/history --run-history-audits
```

这些审计需要自行保留的授权原件，缺失时明确失败，不会自动下载、补造或跳过。默认套件保留公开合成的输入守卫、可逆展示、Fake API和故障场景。旧工作区预检用例也有`history_audit`标记；它们与存档字节审计不同，工程代码演进造成的哈希差异不等于原始响应被篡改。真实LLM、Embedding、Qdrant及重启测试继续使用各自的显式开关，不能把默认跳过当作真实验收通过。

## 许可证与第三方材料

经项目所有者确认具有授权权利，项目自有代码、文档及合成测试语料采用[Apache License 2.0](LICENSE)。第三方依赖、容器镜像及模型仍遵循各自许可证，不因本项目的许可证而被重新许可。模型权重不纳入本仓库或本项目授权范围；运行缓存、数据库、私有资料和原始运行日志也不纳入首次提交候选。

## 本地启动

仅支持本地单操作者预览。当前准备脚本限定 Windows x64；需要 PowerShell、可用网络，以及用户自行准备并启动的 Docker Desktop（Linux containers）。项目脚本仅准备项目内工具、缓存和虚拟环境，不安装 Docker 或修改全局 PATH。

以下命令按 Windows x64 / PowerShell 7 / Docker Desktop Linux Engine 验证。Windows 原生 `_sqlite3` 策略限制继续记录，不修改宿主安全策略；业务运行和测试使用 Linux 容器。B01 的 Qdrant 重启结果保留在历史报告中，B02 另用两个实际 Uvicorn 进程验证 SQLite、原文和分块重启恢复。

1. 在项目根目录准备隔离依赖：

   ```powershell
   .\scripts\bootstrap.ps1
   ```

   使用固定 uv `0.13.5`、Python `3.12.15`，默认执行锁定同步；下载包先校验 SHA256。下载失败会中止，不应通过全局安装绕过。仅首次生成或明确更新依赖锁时使用 `-UpdateLock`，常规启动不更新锁文件。

2. 启动 Qdrant：

   ```powershell
   docker compose up -d qdrant
   ```

   如果只有绝对路径可用，可用项目脚本临时补齐当前命令进程的 PATH。`$dockerExe` 必须由你设置为实际已安装的可执行文件绝对路径；不把本机用户目录写入仓库配置：

   ```powershell
   .\scripts\qdrant.ps1 -DockerExe $dockerExe
   .\scripts\qdrant.ps1 -Action Status -DockerExe $dockerExe
   ```

   脚本显式使用 `desktop-linux` Context（可通过 `-DockerContext` 指定），不修改全局 Context；启动采用 `--no-recreate`，不会为更新配置而重建已有容器。若已有容器配置不符，需要单独处理，不会自动删除或替换。

   Compose 固定 Qdrant `v1.20.0`，只发布到 `127.0.0.1:6333`，数据存于 `qdrant_data` 命名卷。不要使用 `docker compose down -v`，该参数会删除卷数据。

3. 先运行下面步骤 4 的 Linux 验证以准备镜像与环境，再在项目根目录启动业务 API：

   ```powershell
   # 生成仅保存在当前进程环境的随机令牌，不将值写进源码、命令行参数或仓库。
   $env:ENGRAG_ACCESS_TOKEN = & .\backend\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
   $workspaceRoot = (Get-Location).Path
   & $dockerExe --context desktop-linux run --rm --name engrag-studio-api `
     --read-only --cap-drop ALL --security-opt no-new-privileges `
     --network engrag-studio_default `
     --mount "type=bind,source=$workspaceRoot,target=/workspace" `
     --publish "127.0.0.1:8000:8000" `
     --env ENGRAG_ACCESS_TOKEN --env "ENGRAG_QDRANT_URL=http://qdrant:6333" `
     --env ENGRAG_EMBEDDING_ENABLED=true `
     engrag-studio-verify:py3.12.15-uv0.13.5 `
     uvicorn engrag.main:create_app --factory --host 0.0.0.0 --port 8000 --workers 1 --no-access-log
   ```

   容器内监听地址由 Docker 转发，主机仅发布 `127.0.0.1:8000`；不增加 worker 或同时用两个实例占用同一数据目录。令牌只通过环境变量名传入，`data/` 保存原文和 SQLite，已忽略提交；临时容器退出不删除这些项目内数据。原生 `dev.ps1` 仍保留，但不作为当前 Windows 策略限制下的 B02 业务运行入口。

   入口为 [Swagger](http://127.0.0.1:8000/docs)。在 Authorize 中填入本次运行时令牌，先创建知识库，再选择上传文件并提供独立 `filename` 参数；上传请求体是原始二进制流，不是 multipart。Swagger 与健康检查公开，业务 API 全部认证。`/health/live` 仅表示进程存活，`/health/ready` 仍只探测 Qdrant，不代表已配置访问令牌或验证所有业务存储。

4. 运行检查：

   ```powershell
   .\scripts\check.ps1
   ```

   **Windows 原生路径已知阻塞**：本机项目运行时的 `import sqlite3` 独立检查也失败，新增 SDK 相关测试不能收集。此命令在该运行时不能报告整体通过；不要修改安全策略或忽略导入错误来制造通过结果。用户已批准以下 Linux 容器路径：

   ```powershell
   .\scripts\verify-linux.ps1 -DockerExe $dockerExe
   # 首次显式下载固定官方模型到项目 .cache/models，随后执行真实模型测试：
   .\scripts\verify-linux.ps1 -DockerExe $dockerExe -PrepareEmbedding -Embedding
   # 缓存就绪后仅使用本地权重，不联网准备模型：
   .\scripts\verify-linux.ps1 -DockerExe $dockerExe -Embedding
   # 显式允许短暂重启本项目 Qdrant，并验证重启前后数据：
   .\scripts\verify-linux.ps1 -DockerExe $dockerExe -RestartQdrant
   ```

   该入口需要 PowerShell 7。基础镜像来自 uv 官方 GHCR Python 3.12 系列，固定到已验证的 digest；实际 Python 为 3.12.15。仅绑定本项目到 `/workspace`，Linux 虚拟环境与缓存在 `.cache/` 下，不覆盖 Windows 环境。验证容器根文件系统只读、移除 capabilities、禁止新权限、不发布端口、不挂载 Docker socket。宿主显式选择本地 Engine 并核对项目容器；SDK 直连该容器的项目网络 IP。

   pytest 使用 `--capture=sys`，避免 Windows 绑定目录上匿名临时文件的 fd 捕获兼容问题。原生宿主重启 pytest 不在容器中启用；`-RestartQdrant` 会改由宿主协调 `seed → restart → verify → cleanup`，三个 SDK 阶段使用同一新 `run-id`。

   报告分别位于 `.cache/test-results/pytest-linux.xml`、`linux-persistence-controller.json`、`linux-qdrant-persistence.json`（后两者也在同目录）。必须结合命令成功退出、同一 `run-id`、实际启动时间变化和前后快照判断；历史报告存在不代表本轮通过。

   依次执行 Ruff 静态检查、格式检查和 pytest。默认明确跳过真实 Qdrant 测试，跳过不等于通过。Qdrant 启动后使用以下命令显式验证，服务不可用会失败：

   ```powershell
   .\scripts\check.ps1 -Qdrant
   ```

   以上不会重启服务。持久化测试需要单独显式启用，并传入本项目容器完整 ID（`$containerId`）；脚本会先核对资源身份再允许重启：

   ```powershell
   .\scripts\check.ps1 -Qdrant -RestartQdrant -DockerExe $dockerExe -QdrantContainerId $containerId
   ```

   此原生命令需要 Windows SQLite 策略问题已处理；当前已验证路径请用上面的 `verify-linux.ps1`。两种重启入口都会短暂中断指定 Qdrant 服务，仅用于已授权的本地验收；验证同一容器的数据保留，不等价于删除重建、断电恢复或备份恢复测试。Qdrant 容器和卷保留；仅清理本轮创建的临时验证容器与测试集合，不清理其他集合。

   基础测试不调用付费 API。B02 使用真实 SQLite 和文件系统，配合明确的故障注入；实际服务重启报告为 `.cache/test-results/b02-process-restart.json`，Docker 主机 HTTP 验证为 `b02-docker-http.json`。这些结果不代表真实模型效果。

   pytest 报告保存到项目内 `.cache/test-results/pytest.xml`，不提交到仓库。

5. 停止服务：终端按 `Ctrl+C` 停止 API；使用 `docker compose stop qdrant` 停止 Qdrant，保留数据卷。

## 索引构建与检索检查

启动启用 Embedding 的 API 前，先执行上述 `-PrepareEmbedding -Embedding`。准备步骤下载约 487 MB 的官方 ONNX/tokenizer 文件并核对固定 commit/SHA256；只写项目缓存，不使用全局模型缓存。运行时不下载、不加载远程代码，也不切换 Mock。默认未启用模型，缺失缓存或错误哈希会明确失败。

以下接口都需要运行时 Bearer Token。先创建知识库并上传文档，再按表执行；Swagger 提供请求 schema。

| 接口（均以 `/api/v1/knowledge-bases/{kb_id}` 开头） | 用途 |
| --- | --- |
| `POST /index-builds` | JSON `request_id` 为 UUID；默认构建并发布，`publish:false` 仅准备 |
| `GET /index-builds/{build_id}` | 查询构建状态、错误分类、固定配置及清单 |
| `POST /index-builds/{build_id}/retry` | 使用同一快照与 point 身份显式重试；过期快照必须新请求 |
| `POST /index-builds/{build_id}/publish` | 完整核验后检查 corpus/base 版本并事务发布 |
| `GET /indexes/active` | 区分最新语料序号、已发布代及 `index_outdated` |
| `POST /indexes/search` | JSON `query` 与 `limit`；仅返回固定代证据，不调用 LLM |
| `DELETE /documents/{document_id}` | 幂等失效，保留版本；原文和 Chunk 来源返回 410 |
| `POST /index-generations/{generation_id}/collect` | 显式精确范围回收非在用代；不删除共享集合或原文 |

同一内容重复导入复用 Revision；新分块配置只新增 ChunkSet。重新上传失效文档会恢复并递增 `corpus_revision`。A 更新为 B 但未重建时，已发布 A 仍可检索，响应标记落后；失效则立即过滤该文档所有版本。空库可发布零成员代并返回空证据。相同快照仅在核验当前代完整后复用；已发布向量丢失时，原请求重放明确失败，新 `request_id` 会建立新代修复，不伪造幂等成功。

所有模型信息、配置、来源版本和坐标都进入可追溯清单。当前全局串行保护与单构建执行者服务于单操作者预览；不要增加 Uvicorn worker。查询执行完整清单检查，优先一致性，不宣称适合大规模吞吐。单代上限 8192 chunks；推理仅 CPU 两线程、内部 batch 至多 8。故障/真实模型结果分别保存在 `.cache/test-results/`，不提交缓存、文档内容、令牌或模型权重。

## 配置、安全与当前限制

正式检索接口为 `POST /api/v1/knowledge-bases/{kb_id}/retrieval`，正文示例：

```json
{"query":"新索引发布时为什么要比较语料版本？","top_k":5}
```

请求需要 Bearer Token 和已发布的索引，`top_k` 为1至100的严格整数。响应包含固定 generation、当前/发布语料序号、`index_outdated`、服务端 trace_id、查询配置、耗时诊断和 Evidence 数组。每条 Evidence 绑定知识库、代、DocumentRevision、ChunkSet和Chunk，保存版本文件名、原文片段、字符/UTF-8字节半开范围、一基行号、Chunk/原文哈希、认证来源相对链接及 raw_score。trace_id 与 `X-Request-ID`、`X-Trace-ID` 一致；不记录查询原文或令牌。

`raw_score` 是原始 Cosine 检索分数，不是答案正确概率。接口不判断能否回答：有候选标为 `candidates`，无可读候选标为 `no_evidence`。固定20题中的4条无参考答案样例如实保存候选，不能据此声称已实现自动拒答。所有片段均标记 `untrusted:true`，本阶段不执行文档或查询中的指令。

`ENGRAG_BLOCKED_DOCUMENT_IDS` 接受JSON UUID数组，启动时冻结为全局读取拒绝策略；默认空。它同时保护新检索、旧检索、原文、Chunk和文档版本读取，被屏蔽文档在列表分页前排除，重新上传已有被屏蔽文档也会拒绝。Docker运行时如需设置，应显式追加 `--env ENGRAG_BLOCKED_DOCUMENT_IDS`；不要误认为容器会自动继承未传入的宿主变量。这是单操作者服务策略，不是每用户ACL或RBAC；调整策略需要重启服务。

查询开始固定发布代，校验原文/坐标/哈希、全代向量清单，并在Top-K前筛选未失效且可读文档。更新文档头仍允许旧发布版本，显式失效则立即排除。无分数阈值时，短返回、重复候选、错范围或来源不一致全部失败，不能返回半份证据。错误区分422输入、409无发布代/模型不兼容、504依赖超时、503依赖或完整性故障，不回退Mock。

耗时使用请求局部单调时钟：`lock_wait_ms`、快照、输入校验、来源校验、向量校验、编码、搜索和Evidence校验；`total_ms` 包含等待与DTO准备，不包含网络传输。当前仍每次完整扫描清单，小语料优先一致性，不是吞吐基准。

固定语料与人工确认标签见 [评测集](evals/datasets/dense-retrieval-v1.json)和[标注核对表](evals/datasets/dense-retrieval-v1-labels.csv)。使用既有 `verify-linux.ps1 -DockerExe $dockerExe -Embedding` 可执行真实模型评测；逐题结果输出 `evals/results/b04-dense-v1.json`，模型身份、语料/题集哈希和失败样本一并保存。相关性按文档标注、指标按实际前5个Chunk排名计算，重复文档占位；只对12条可回答题计算Hit@5/MRR@5，失败请求保留分母。这是经反复运行的冒烟集，后续仍需独立留出集。

配置默认只读取进程环境。`dev.ps1` 会在项目根目录 `.env` 存在时通过 Uvicorn 显式加载，可参考 `.env.example` 创建本地配置；真实 `.env` 不提交。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `ENGRAG_QDRANT_URL` | `http://127.0.0.1:6333` | Qdrant 根地址；禁止内嵌凭据、查询参数、片段或子路径 |
| `ENGRAG_QDRANT_TIMEOUT_SECONDS` | `2` | 探测超时秒数，必须大于 0 且不超过 10 |
| `ENGRAG_EMBEDDING_ENABLED` | `false` | 准备模型后显式启用构建与检索；状态查询/失效/回收不加载模型 |
| `ENGRAG_TEST_QDRANT_URL` | `http://127.0.0.1:6333` | 仅供显式启用的真实服务测试使用；不会自动从根目录 `.env` 加载 |
| `ENGRAG_ACCESS_TOKEN` | 无 | 32–512 个不含空白的可见 ASCII 字符；缺失时业务返回 503，不生成默认令牌 |
| `ENGRAG_DATA_DIR` | `<项目>/data` | 必须是项目子目录；逐级拒绝链接，数据库与原文位于同一受控根目录 |
| `ENGRAG_UPLOAD_TIMEOUT_SECONDS` | `30` | 请求正文总读取时限；范围为大于 0、不超过 120 秒 |
| `ENGRAG_CHUNK_SIZE` / `ENGRAG_CHUNK_OVERLAP` | `400` / `64` | Unicode 码点窗口及重叠；重叠不超过窗口一半，每版本/参数最多 4096 块 |
| `ENGRAG_LLM_MODE` | `disabled` | `fake`仅确定性演示，`ollama`为真实本地模型；无自动回退 |
| `ENGRAG_OLLAMA_URL` / `ENGRAG_OLLAMA_MODEL` | `http://127.0.0.1:11434` / `qwen3:1.7b` | Linux项目网络使用`http://engrag-ollama:11434`，不发布模型宿主端口 |
| `ENGRAG_OLLAMA_MODEL_DIGEST` | 无 | 启用真实模式必须固定模型摘要，显式准备记录见`.cache/test-results/ollama-model.json` |
| `ENGRAG_LLM_CONTEXT_TOKENS` / `ENGRAG_LLM_MAX_OUTPUT_TOKENS` | `4096` / `512` | 默认大配置尚未联合验证；本次受控配置2048/128，环境示例显式采用它 |
| `ENGRAG_LLM_TIMEOUT_SECONDS` / `ENGRAG_RAG_TIMEOUT_SECONDS` | `90` / `180` | 模型与整次问答时限，最终过期结果不发布；同步执行不保证硬取消 |

- Python 范围为 `>=3.12,<3.13`；依赖声明在 `backend/pyproject.toml`，具体解析版本以 `backend/uv.lock` 为准，不手工伪造锁文件。
- 工具、缓存和虚拟环境位于项目内；`.tools/`、`.cache/`、`backend/.venv/`、模型缓存、运行数据和真实 `.env` 不提交。
- 所有 Docker 发布端口默认仅绑定 `127.0.0.1`。不得把令牌写入前端源码或仓库。
- B02 使用单操作者共享令牌，不宣称实现账户、RBAC 或多租户；令牌在业务正文解析前用 `compare_digest` 校验，拒绝请求不回显秘密或正文。
- 未找到 `docker` 命令可能是未安装或 PATH 未配置，不能直接推断安装状态。项目不会自动安装 Docker Desktop。
- 运行时和模型下载失败、资源不足或真实依赖不可用时，相应测试保持未完成，不宣称成功。
- 不执行任何业务仓库代码，不自动暂存、提交或推送Git；项目自有材料的Apache-2.0授权范围见本文许可证说明。

## B05-B 证据问答

正式接口：`POST /api/v1/knowledge-bases/{kb_id}/rag/answers`。使用已有Bearer令牌、已发布索引和显式启用的Embedding/ChatModel；生产Lifespan负责创建及关闭模型客户端。

```json
{"query":"After updating the database, how should cache-aside handle a Redis entry?","top_k":1}
```

返回`status`（answered或insufficient_evidence）、`answer`、`citations`、`model_info`、实际可获取的`usage`、`generation_id`、`trace_id`、配置与分阶段耗时。每条citation包含本请求ID、逐字quote和完整B04 Evidence，来源链接仍需认证。无可用证据直接证据不足、不调用模型；有候选也允许模型拒答。失败使用非2xx及统一error，不用200+failed；非法结构/引用、未完成输出不截取为成功，无自动修复或Mock回退。运行前须重新确认宿主资源，单次短事实已验证不等于长文档、持续负载或通用答案质量通过。

最终检查覆盖全部送入模型的来源，原代被新代取代仍可返回；删除、不可读、GC和损坏则终止。`support_assessment=citation_and_exact_quote_only`只说明引用成员和逐字片段通过，不保证答案语义受到支持，也不把原始检索分数当成正确概率。B05-C已完成技术执行，后续质量修复及实验见当前阶段门禁；本节保留B05-B交付约定。

受控验证入口为`verify-rag.ps1 -Stage b1/b2/b3`；每批有结果时拒绝覆盖。首次64输出Token真实请求返回502未完成；用户追加授权的`-Stage b3-128`只复用原索引再执行一次，128上限下实际输出96Token并成功。此分支是该次明确补充授权的记录，不代表遇错自动扩容重试。命令与资源、失败/成功原件位于`.cache/test-results/b05-b/`。本轮不建立生产部署镜像或新增Compose API服务。

## B05-C 固定冒烟评测

评测复用原15份公开合成文档和20题，原问题及人工确认的相关性标注不变。`evals/configs/rag-smoke-v1.json`固定2048上下文/256输出/think=false/Top-K=5；与B05-B的64/128配置分开。`evals/datasets/rag-smoke-v1-rubric.json`是新增事实rubric草稿，不继承旧相关性标注的人工确认状态。

在已有Linux验证环境逐批执行`verify-rag-eval.ps1 -Batch <批次>`，不提供一次启动全部题目的选项：先`c1`离线框架测试、`prepare`冻结语料索引，再`c2`两题，检查后才执行`c3a`至`c3e`各4/4/4/4/2题；每批及每题均须最新宿主资源许可。评测旁观正式Adapter和RAG，分别记录独立检索、实际RAG候选、实际入模Evidence和原始模型响应；不复制检索或选块逻辑，不增加生产调试接口或LLM评委。旧结果不得覆盖，所有失败也保留。

本次共20次真实生成，已由Ollama访问日志核对，无自动生成重试；C3d遇Windows跨系统许可文件占用后，只恢复尚未进入模型的I01/I02，N03/N04未重跑。握手改为按nonce发布不可变文件，技术执行器修订单独留证，参数/Prompt/评分规则未改。全量离线回归292通过、9个真实服务/重启marker跳过；跳过不是通过。资源规则另有8项合成计数测试，不实际分配大内存。

完整结果在`.cache/test-results/b05-c/report.json`、逐题可读报告`report.md`和审阅表`review.csv`，原件在`cases/`。语义标签为助手逐断言对照草稿，用户已选择暂不确认、将给出修订；A03/A07继续待审。检索Hit@5/MRR@5均1.0不等于回答正确；A08行号、A09维度、A12恢复状态出现事实错误，A11引用改写被拒，N01/N02/S01拒答契约失败。当前不建议P1-A效果验收通过，不自动进入LangGraph。

收尾发现并修复近10秒提交增长规则的本地时间/UTC比较问题；合成计数回归通过，按修正规则回放已保存样本未达阈值，但不能补证未采样瞬间。未改系统时区、资源门槛或安全策略。后续新配置或新run应单独设计身份与目录，不能删除本次原件绕过防重跑保护。

## B02 接口与数据约定

所有下列路径以 `/api/v1/knowledge-bases` 开头，均需要 Bearer 令牌：

| 操作 | 相对路径 |
| --- | --- |
| 创建/分页列出知识库 | `POST <prefix>`、`GET <prefix>?offset=0&limit=200`，无尾部斜杠 |
| 知识库详情/分页文档列表 | `GET /{kb}`、`GET /{kb}/documents` |
| 上传原始文件流 | `POST /{kb}/documents?filename=说明.md` |
| 不可变版本与历史 | `GET /{kb}/revisions/{revision}`、`GET /{kb}/documents/{document}/revisions` |
| 原文字节下载 | `GET /{kb}/revisions/{revision}/source` |
| 分块集合及来源片段 | `GET /{kb}/revisions/{revision}/chunk-sets`、`GET /{kb}/revisions/{revision}/chunk-sets/{set}/chunks` |
| 查询导入状态 | `GET /{kb}/imports/{attempt}` |

知识库、文档、版本和分块集合列表支持 `offset/limit`，上限 200；分块接口返回总数。版本中的 `chunk_sets` 是前 100 项摘要，`chunk_sets_total` 给出总数，完整集合可用分页接口读取。列表排序稳定，但不宣称跨多次请求的并发快照。

逻辑文档身份为知识库内 NFC/casefold 后的文件名；实际原文用服务端 UUID 保存，文件名从不拼接落盘路径。版本以原始字节 SHA256 去重，A→B→A 复用原 A，当前头另行更新。UTF-8 BOM、CRLF、CR、LF 和 Unicode 正文不归一化；空白、非法 UTF-8、二进制控制字符和超过 1 MiB 的内容被拒绝。

Chunk 的字符与字节范围都从 0 开始、右端不含；字符单位是 Unicode 码点，不能直接当成 JavaScript UTF-16 索引。行号从 1 开始，CRLF 作为一个换行。字符窗口可跨标题或代码块，不保证语义边界，也不保证 E5 token 上限。B03 改用 tokenizer 时应生成新 ChunkSet，不改旧 Revision。

当前 5 MiB 限制只统计当前文档头的原始字节，不是全部历史文件的磁盘配额。失败导入有独立记录；无法核对提交时保留意图与文件，返回 503 而非伪报完成。原文及数据库的保护面是远程不可信输入，不宣称防御同权限宿主进程主动篡改。

## 项目导航

| 文件或目录 | 用途 |
| --- | --- |
| [AGENTS.md](AGENTS.md) | 长期开发、安全和协作约束 |
| [总体架构](docs/architecture.md) | 模块边界、数据流和存储权责 |
| [需求](docs/requirements.md) | 功能、非功能及后续 M04 验收契约 |
| [技术决策](docs/decisions/) | 关键取舍和重审条件 |
| [路线](tasks/roadmap.md) | 六周阶段与优先级 |
| [第一阶段](tasks/phase-01.md) | 当前批次、验收及环境阻塞 |
| `backend/` | 后端代码、依赖和测试，随批次实施 |
| `scripts/` | 项目级准备、启动和检查入口 |

本项目不提供未经实测的性能或效果承诺。20 条初始样例仅为冒烟集，后续建立独立留出集。

## P1-R R1：协议与引用修复

以下保留R1当时的交付记录；R1-V及后续R2实验已有分阶段验收，当前执行范围以文首与阶段说明为准。历史派生报告的已知例外以[历史异常记录](tasks/phase-01.md#历史异常记录)为准，不将本节的当时记录解释为所有历史产物均保持不变。

B05-C技术执行已通过，P1回答质量仍未通过。R1只做离线验证，不证明Ollama分支Schema兼容性或真实答案已改善。

公共问答API字段保持兼容。内部模型回答改为`status/answer/citation_ids`；拒答只允许`status=insufficient_evidence`，服务端严格验证后才映射为空答案和空引用。未知字段、非法组合和旧内部格式均明确失败，不自动规范化或重试。模型不生成quote，服务端使用本次入模Evidence完整片段构建引用，保留原Generation及全部入模来源的发送前复核。引用有效仍不证明事实支持。

历史原始20题和报告保持不变。`evals/reviews/b05-c-review-v2-decisions.json`记录九维映射决定，独立评分器位于`backend/src/engrag/evaluation/scoring_v2.py`；分子、分母、部分、待审及不适用均分别输出。Linux离线验证入口为`scripts/verify-r1.ps1 -TestSet targeted`或`-TestSet regression`；失败后修正再验证应指定新的`-ReportName`，禁止覆盖旧结果。全部使用`--network none`，不启动真实模型或下载依赖。
