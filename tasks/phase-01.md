# P1：最小 RAG 闭环与工程强化

## 1. 阶段边界与当前批次

2026-10-25当前门禁：P1本地工程基线整理已验收；当前只完成已批准的许可证、文档及首次提交候选整理。首次Git暂存、提交和推送尚未获批，真实Git干净克隆尚未验证，远程GitHub Actions尚未运行。本批不运行真实LLM、不下载4B、不调整现有Ollama资源，交付后停止。

工程验收证据来自不含历史缓存的独立目录：实际安装锁定依赖后，默认离线回归588通过、0失败、14跳过，Ruff检查通过。该结果不等于真实Git克隆或远程CI已通过，也不代表P1回答质量通过。默认测试保留公开合成守卫与业务回归；历史原件审计通过`--run-history-audits`显式启用。工程代码哈希漂移单独说明，原始20题、模型响应及已确认评分不改写。

项目所有者已选择Apache-2.0并确认自有代码、文档和合成语料的授权权利；许可证与第三方范围见README。R2-F未证明严格回答质量改善；R2-G模型能力实验尚未执行，既有条件授权不构成本轮执行许可。R3与P2尚未启动，原36次与剩余6次实验均不执行。

- **P1-A**：通过 Swagger 完成 MD/TXT → Chunking → 真实 Embedding → Qdrant Dense Search → 本地 LLM 带来源回答，并有免费单元/最小集成测试。
- **P1-B**：P1-A验收后强化迁移与恢复矩阵、观测和部署复核。本轮仅补公开工程基线所需的基本CI及可复现性，不代表P1-B全面启动。
- 发布原子性、读取一致性、引用有效性和本地访问边界是 P1-A 正确性要求，不能以“工程强化”为由推迟。
- 不包含 Vue、LangGraph 多 Agent、AI Coding 或后期基础设施。

| 批次 | 范围 | 状态 |
| --- | --- | --- |
| B01 | 规范文件；项目级工具/依赖；FastAPI 骨架；Qdrant Compose；存活/就绪检查；相应测试 | 已补齐真实 Qdrant 就绪验证，原批次 34 项通过 |
| B01-R | 官方 SDK Dense 适配、真实写入/范围检索/重启持久化 | Linux 容器路径已通过真实存储与宿主受控重启验收；Windows 原生策略限制仍存在 |
| B02 | 业务令牌校验、安全原文接入、不可变版本、来源分块、SQLite 持久化 | 用户已条件验收；保留 Windows 已知限制 |
| B03-A | 固定真实本地 Embedding、编码及 token/向量校验 | 实现并通过真实模型与 Qdrant 冒烟 |
| B03-B | 不可变索引快照、幂等写入、完整核验与原子发布 | 实现并通过真实模型/API/SQLite/Qdrant 闭环 |
| B03-C | 一致性、故障恢复、范围回收与回归 | 用户已条件验收；B03历史结果保留 |
| B04 | Dense Retrieval、结构化Evidence、固定20题检索冒烟 | 用户已条件验收，不含LLM问答 |
| B05-A | 本地ChatModel适配、真实模型与结构化输出 | 用户已条件验收；原始验证记录保留 |
| B05-B | 复用正式Evidence的RAG问答与引用复核 | 用户已条件验收；64失败与128成功原件均保留 |
| B05-C | 20题真实端到端输出、事实检查及人工核对 | 技术执行已验收；用户已确认九维裁定及A03/A07/A04修订，历史原件不改写；P1回答质量最终验收仍未通过 |

批次可按实际依赖继续拆小；B01 成功不等于 P1-A 已完成。B01 仅健康检查/Swagger，不声称已实现业务认证、文档导入或 RAG。

### 历史异常记录

2026-10-25工程整理期间，旧`scripts/test-resource-guard.ps1`曾覆盖`.cache/test-results/b05-c/resource-guard-regression.json`合成回归报告。覆盖前原始字节未保留，无法确认该派生报告保持不变，也无法提供其覆盖前哈希。不得推测或伪造旧哈希，不声称所有历史产物均完整保留。

原始模型响应另行通过独立哈希审计，相关历史原件审计为2通过；该结果与上述派生报告例外分开记录。资源守卫脚本已改为每次写入新的`.cache/test-results/resource-guard/<GUID>/report.json`，后续合成回归不再写回B05-C目录。原始报告、异常处置和独立审计记录继续本地保留，不将私有日志或全部缓存加入候选。

以下旧批次记录保留当时的观察、授权及结论；其中“评分待确认”“下一批”或模型兼容性未验证等表述不覆盖本节带日期的当前状态。

## 2. P1-A 验收

| 编号 | 方法 | 通过条件 |
| --- | --- | --- |
| A01 | Windows + Docker Desktop 按 README 启动 | 项目依赖可复现、端口绑定回环、健康检查准确，无付费 API 依赖 |
| A02 | 固定 UTF-8 MD/TXT 导入并提问 | 完成索引、回答、查看原文证据闭环 |
| A03 | 重复相同输入和配置 | 不重复累计文档版本和 chunk |
| A04 | 修改文档并发布；注入发布前失败 | 成功后新查询使用新代；失败时旧代可用、半成品不可见 |
| A05 | 构建中终止并重启 | 未完成状态可识别，显式重试安全，不自动发布 |
| A06 | 两个相似知识库查询 | 不串库、不跨代，不使用不兼容 Embedding |
| A07 | 删除来源并模拟向量清理失败 | 删除完成后新查询不使用来源；引用返回原版本或明确失效 |
| A08 | 核对响应引用 | 全部来自实际证据，能定位正确版本和原文位置 |
| A09 | 空库、非法/超限输入、模型与 Qdrant 故障 | 稳定错误，无伪造成功或静默 Mock 降级 |
| A10 | 真实 Embedding + Qdrant 的 12 条可答冒烟题 | 建议 Hit@5 至少 10/12，保存逐题候选与配置 |
| A11 | 真实本地 LLM 回答同组题 | 建议至少 10/12 含预设关键事实且证据支持，人工事实检查单独标记 |
| A12 | 4 条无答案题、2 条注入题、2 条范围题 | 无答案明确不足，引用不伪造，无越界或提权 |
| A13 | 免费自动化测试与重启验证 | 单元/最小集成通过；已完成数据可恢复；跳过和失败如实记录 |
| A14 | 索引协议竞争与回收边界检查 | 发布 CAS、删除/发布及固定读代符合 ADR-0002；未提供回收入口时禁止自动回收，启用入口前验证非 active 检查和失败重试 |

20 题仅是冒烟集，不是效果基准。保存每题输入、标注、检索候选、回答、引用、结果与错误；记录模型身份、语料/配置版本和运行环境。独立留出集后续建立，不能以调参集成绩证明泛化能力。

Mock 只验流程。没有真实模型、Docker 或依赖时，相应验收保持未完成。没有跑过的命令、质量或性能不能标为通过。

## 3. 环境阻塞与批次报告

本轮首次检查观察到：`python` 指向不可用 Windows 商店别名，`uv`、`docker` 不在 PATH，当前目录尚非 Git 仓库。此为当次观察，不据此断言 Docker Desktop 未安装。

随后已在项目内校验并准备 uv `0.13.5`、Python `3.12.15`、`backend/.venv` 和实际生成的 `uv.lock`；未通过全局安装解决环境问题。

### B01 实际验证记录

验证平台为 Windows x64、PowerShell `7.6.5`、Python `3.12.15`，日期为 2026-10-24。

| 命令或检查 | 实际结果 |
| --- | --- |
| `scripts/bootstrap.ps1 -UpdateLock` | 成功下载并校验项目 uv、准备 Python、生成锁文件并安装依赖；28 个包参与解析 |
| `scripts/bootstrap.ps1` | 按锁重复同步成功，没有改写锁文件 |
| `scripts/check.ps1` | Ruff 检查及格式检查通过；pytest 为 33 passed、1 skipped、1 warning |
| 实际运行 `scripts/dev.ps1` 后发起 HTTP 请求 | `/health/live` 为 200；`/docs` 和 `/openapi.json` 为 200；OpenAPI 仅有两个健康端点 |
| Qdrant 不可用时发起 HTTP 请求 | `/health/ready` 为 503，返回 `unready` 与 `qdrant: down`，没有伪报就绪 |
| PowerShell 脚本语法及环境隔离检查 | 4 个脚本语法通过；进程、用户和系统 PATH 均未改变，调用前不存在的工具进程变量正确移除 |
| Docker Compose 与真实 Qdrant | 当前 PATH 无 docker 命令，未启动/验证镜像；真实 Qdrant 测试明确跳过，不计通过 |
| 真实 Embedding、Ollama、20 题冒烟 | 本批未实现，未运行，不计通过 |

pytest 逐用例结果保存在 `.cache/test-results/pytest.xml`，这是 B01 工程测试结果，不是 20 题 RAG 冒烟结果。测试中 6 项 API 集成使用 HTTP 替身，其余覆盖配置、探测异常和 Compose 保护约束；它们不证明真实 Qdrant 运行成功。唯一警告来自 FastAPI/Starlette TestClient 对 `httpx` 的弃用提示，未屏蔽，后续按官方兼容说明处理。

环境隔离检查发现并修复了 PowerShell 将原先不存在的环境变量恢复为空串的问题；修复后已重新验证。开发服务在 HTTP 检查后停止，不留后台服务。

恢复真实依赖验收需要用户准备并启动 Docker Desktop，或提供已有 `docker.exe` 的明确路径；随后执行 `docker compose up -d qdrant` 与 `scripts/check.ps1 -Qdrant`。不得用 Python 本地向量替身替代这项验收，也不自动安装 Docker、修改全局 PATH 或切换其他服务。

### B01 新增项目文件

- 规范与入口：`AGENTS.md`、`README.md`。
- 设计：`docs/architecture.md`、`docs/requirements.md`、`docs/decisions/0001-modular-monolith.md`、`docs/decisions/0002-index-generation-consistency.md`、`docs/decisions/0003-local-models-and-evaluation.md`、`docs/decisions/0004-tool-security.md`。
- 任务：`tasks/roadmap.md`、`tasks/phase-01.md`。
- 根配置：`.gitignore`、`.gitattributes`、`.env.example`、`compose.yaml`。
- 依赖：`backend/pyproject.toml`、`backend/uv.lock`、`backend/.python-version`。
- 应用：`backend/src/engrag/__init__.py`、`backend/src/engrag/main.py`、`backend/src/engrag/core/__init__.py`、`backend/src/engrag/core/config.py`、`backend/src/engrag/core/health.py`。
- 测试：`backend/tests/conftest.py`、`backend/tests/unit/test_config.py`、`backend/tests/unit/test_health.py`、`backend/tests/unit/test_compose.py`、`backend/tests/integration/test_api.py`、`backend/tests/integration/test_qdrant.py`。
- 脚本：`scripts/project-env.ps1`、`scripts/bootstrap.ps1`、`scripts/dev.ps1`、`scripts/check.ps1`。

工具包、缓存、虚拟环境和生成的测试报告仅为本地运行产物，已列入忽略规则。目录尚未初始化 Git，未暂存或推送任何文件。

### B01 原理与学习要点

应用工厂在启动时校验配置，lifespan 创建并在关闭时释放 HTTP 客户端。存活检查只回答进程是否能服务；就绪检查实际访问 Qdrant `/readyz`，依赖不可用时返回 503，因此外部依赖故障不会被误报为进程崩溃，也不会被伪装成应用就绪。

配置不隐式搜索 `.env`，启动脚本仅显式加载项目根配置；工具版本、Python 补丁和依赖锁分别管理。代价是当前工具准备入口限定 Windows x64，尚未验证其他系统或 Windows PowerShell 5.1。

可用于面试讨论：liveness 与 readiness 的区别；为何 HTTP 客户端放在 lifespan；锁文件与依赖版本范围各解决什么问题；为何 ASGI/HTTP 替身测试不能替代真实数据库集成；回环绑定与认证分别防护什么边界。

### B01-R 初次验证与阻塞记录

用户提供 Docker 绝对路径后，2026-10-24 独立验证如下；此前 B01 的 Docker 未验证记录保留为历史，不再代表当前状态。

| 检查 | 实际结果 |
| --- | --- |
| 用户提供的绝对路径执行 `docker version` | CLI/Engine 均为 29.9.2，Docker Desktop 4.96.3，Windows AMD64 / Linux Engine AMD64，Context `desktop-linux` |
| 当前命令进程 PATH 和 Compose | PATH 缺 Docker 目录；仅进程级补齐后可用，Compose v5.6.1；未改变用户/系统 PATH 或全局 Context |
| `docker compose config --format json` | 配置有效；唯一发布为 `127.0.0.1:6333`，存储为命名卷 |
| 启动前项目资源检查 | 尚无本项目容器与命名卷；未删除既有资源 |
| `docker --context desktop-linux compose up -d qdrant` | 镜像下载成功，新建项目容器与命名卷，Qdrant `/readyz` 为 200 |
| `scripts/qdrant.ps1 -DockerExe $dockerExe` | 支持显式路径和进程级 PATH，`--no-recreate` 保留已有容器；退出后 PATH 恢复 |
| 实际启动 FastAPI 后请求 | `/health/live`、`/health/ready` 均为 200，Qdrant 为 up；随后停止临时 API，Qdrant 保持运行 |
| 原 B01 测试逐文件执行并添加 `--run-qdrant` | 34 passed、1 warning；真实就绪测试不再跳过 |
| 新增向量测试的默认 pytest | 收集阶段 3 errors；尚未执行真实写入、检索或重启测试 |
| 独立 `import sqlite3` | 同样失败：`DLL load failed while importing _sqlite3`，系统提示应用程序控制策略阻止文件 |
| Ruff 与 PowerShell 语法检查 | 静态检查通过；5 个项目脚本语法通过 |
| 缺少服务开关时启用重启测试 | pytest 配置阶段正确拒绝，未执行 Docker 动作 |

向量适配使用官方 `qdrant-client==1.20.0`（实际版本见锁文件），新增项目依赖共解析 37 包。适配层采用余弦 Dense Search、知识库+generation 双范围过滤、包含范围的稳定 point ID、整批校验和 `wait=True` 完成状态检查；不负责业务授权、Embedding 或 active generation 发布，不能据此宣称 M01/M02 完成。

重启测试单独要求 `-Qdrant -RestartQdrant -DockerExe $dockerExe -QdrantContainerId $containerId`。实际重启前必须核对完整 ID、项目/服务/工作目录标签、固定镜像、回环端口及命名卷。只清理本次成功创建的唯一测试集合，不删容器或卷。该测试尚未执行；同容器正常重启也不等于删除重建、断电或备份恢复验证。

当前已确认问题发生在 Python SQLite 扩展加载链，Docker 引擎与 Qdrant 本身可用。尚未读取系统策略日志，不能确定具体受阻 DLL 或策略条目；不得直接关闭安全隔离、放宽目录权限或重装 Docker。该阻塞也会影响后续 SQLite 元数据实现。

原 B01 真实就绪回归报告为 `.cache/test-results/pytest-foundation-qdrant.xml`。原生持久化测试设计写入 `.cache/test-results/qdrant-persistence.json`，该原生路径尚无通过证据；不能把历史或不存在的报告当作成功结果。当时 Windows 原生完整套件不通过，最终批准的 Linux 路径结果见下一节。

本批实际修改：`backend/pyproject.toml`、`backend/uv.lock`、`scripts/check.ps1`、`backend/tests/conftest.py`、`README.md`、本文件；新增 `backend/src/engrag/adapters/__init__.py`、`backend/src/engrag/adapters/vector/__init__.py`、`backend/src/engrag/adapters/vector/qdrant.py`、`scripts/qdrant.ps1`、`backend/tests/unit/test_vector_index.py`、`backend/tests/integration/test_qdrant_storage.py`、`backend/tests/integration/test_qdrant_persistence.py`。没有改变 Compose 全局配置，没有暂存或推送。

学习要点：point ID 必须纳入知识库和代，否则同 chunk 身份可能跨范围覆盖；检索前置过滤与响应范围复核不能代替业务授权；`wait=True` 的写入完成不等于跨 SQLite/Qdrant 发布原子性；容器重启后必须用新客户端核对向量和 payload，而不是只查看端口存活。

### B01-R 已批准的 Linux 路径与最终结果

用户随后明确批准增加 Linux 容器验证路径，保留官方 SDK。以下为最终结果，前述 Windows 失败保留为诊断记录，不能解释为 Windows 原生 SDK 已修复。

实际入口：`scripts/verify-linux.ps1 -DockerExe $dockerExe -RestartQdrant`，其中可执行文件路径仅由运行时显式传入，不写入仓库。此入口需要 PowerShell 7。

| 项目 | 最终实际结果 |
| --- | --- |
| Linux 基础镜像 | uv 官方 `0.13.5-python3.12-trixie-slim`，digest 为 `sha256:9b8477a5f2e2f96fa99eaecb7680c1c4c9f527926430f3b630bfb2c3641f8f20`；实际 Python 3.12.15、SQLite 3.46.1 可导入 |
| Linux pytest | 81 项收集，80 passed、1 skipped、1 warning；真实向量存储集成已通过 |
| 唯一跳过项 | Windows 原生宿主重启 pytest；容器不挂 Docker socket，由下述独立宿主流程补验重启 |
| 宿主受控持久化 | 实际完成 SDK seed、宿主 restart、新容器/新客户端 verify、限定 cleanup，命令成功退出 |
| 运行身份 | `0b187c94-30d9-417f-91ee-fa3e141a16a2`，SDK 与宿主报告 run-id 一致 |
| Qdrant 容器 | 完整 ID `208c43ebd3a603948bcde37abbd4a5ba1e0be56ff112b268e6a964aabbe98ec2`，重启前后 ID 与命名卷不变 |
| 重启证据 | StartedAt 从 `2026-10-24T07:28:30.408890678Z` 变为 `2026-10-24T07:57:20.79940133Z`，均为 UTC；不是只检查端口存活 |
| 数据证据 | 前后各 2 条记录；point ID、向量、payload 完全一致，查询排序和分数校验通过 |
| 清理与保留 | 本轮测试集合清理成功，最终集合数 0（启动前本项目无数据）；Qdrant 容器和命名卷保留，未删除既有容器或卷 |
| 环境与静态检查 | 依赖锁未改写；进程 PATH 恢复，用户/系统 PATH 未改变；Ruff 检查和 18 个 Python 文件格式检查通过，6 个 PowerShell 脚本语法通过 |

验证容器只绑定当前项目、根文件系统只读、移除 capabilities、禁止新权限、不暴露端口、不挂载 Docker socket。Linux 环境在 `.cache/linux-venv`，与 Windows `backend/.venv` 分离。宿主检查实际 Docker endpoint 必须是已批准的本地命名管道，并固定项目容器、卷和网络 IP，防止重启远端却验证本地的假通过。该问题由独立审查发现，触发场景核对后已修复，并加入离线拒绝用例。

过程中另有三项实际失败及处理：Docker 构建凭据助手缺 PATH，进程级补齐后解决；Docker Hub OAuth IPv6 连接超时，未改 DNS/代理，改用官方 GHCR 组合镜像并锁定 digest；Windows 绑定目录上的匿名临时文件捕获失败，改用 pytest 内存捕获后解决。首次完整测试还发现同名 FastEmbed/REST `QueryResponse` 夹具混淆，仅修正测试模型导入后重跑，最终生产存储测试通过。

可复核证据：`.cache/test-results/pytest-linux.xml`、`.cache/test-results/linux-persistence-controller.json`、`.cache/test-results/linux-qdrant-persistence.json`。主会话已解析 JUnit 核对 0 errors/0 failures，并交叉检查两份 JSON 的 run-id、状态、启动时间及前后 points；本轮报告不能替代未来真实 Embedding/LLM 或 20 题冒烟结果。

Linux 路径另外新增 `backend/Dockerfile.verify`、`backend/.dockerignore`、`scripts/verify-linux.ps1`、`backend/tests/support/vector_persistence.py`；修改原生持久化测试补 endpoint guard，修改 `docs/decisions/0001-modular-monolith.md` 记录用户批准的运行时补充。所有缓存与报告仍为本地忽略产物，无全局配置修改、暂存或推送。

上述 B01-R 结束后的下一步为 B02，随后用户单独批准的 B02 范围与实际结果记录如下。

### B02 文档接入与来源分块

用户明确将 B02 限定为认证、UTF-8 MD/TXT 上传、不可变版本、来源分块、基础持久化与测试，索引发布移交 B03。Windows 原生 SQLite 问题只记录，不再排查或修改安全策略。按用户补充决定，本阶段仅用 architect 与 code_reviewer，业务和测试由主会话串行编写。

| 开发批次 | 交付与实际 Linux 回归 |
| --- | --- |
| B02-A 基础 | 六表迁移、受控原文目录、字符/字节来源范围；98 passed、1 skipped |
| B02-B API | 统一认证、原始文件流、版本复用与查询；113 passed、1 skipped |
| B02-C 故障与恢复 | 文件/DB/提交确认/清理异常、不可变与复合 FK、实际进程重启；134 passed、1 skipped |
| 独立审查修正与最终回归 | 修复列表静默截断，补翻页与链接、错误脱敏、损坏原文重传测试；139 passed、1 skipped、1 既有警告 |

最终命令为 `scripts/verify-linux.ps1 -DockerExe $dockerExe`，真实环境 Python 3.12.15、SQLite 3.46.1、SQLAlchemy 2.1.6、Alembic 1.20.1。140 项收集，0 failures、0 errors；唯一跳过为 B01 原生 Qdrant 宿主重启用例，本阶段不重启 Qdrant。警告仍为既有 FastAPI/Starlette TestClient 对 httpx 的弃用提示，未屏蔽。B02 未调用模型或付费 API。

最终报告：`.cache/test-results/pytest-b02.xml`；基础和 API 批次报告分别为 `pytest-b02-foundation.xml`、`pytest-b02-api.xml`。`b02-process-restart.json` 记录同一容器内两个不同 PID 的实际 Uvicorn 子进程：停止后重新启动，版本、原文、Chunk 一致，重传仍复用原版本。`b02-docker-http.json` 为另一次主机经 Docker 回环端口访问的实际结果：Swagger 200、未认证 401、知识库创建及文件上传 201、原文相等；临时 API 容器已停止并自动清理，Qdrant 容器和卷保留。

#### 数据与异常契约

- `KnowledgeBase` 记录当前语料序号；`Document` 用知识库+NFC/casefold 文件名作为逻辑身份，当前头与历史版本分开。
- `DocumentRevision` 用 `(document_id, SHA256原始字节)` 唯一标识，保存 UUID 原文键、原始名称、字符/字节长度和 UTC 时间；相同字节不新增版本，A→B→A 复用 A 并改变当前头。
- `ChunkSet` 记录版本、算法、规范参数 JSON、fingerprint 和数量；`Chunk` 绑定该集合及同一个 Revision，保存稳定 ID、序号、半开字符/UTF-8 字节范围、一基行号和切片哈希，不重复保存正文。
- `ImportAttempt` 记录 processing/ready/failed/interrupted、预留原文键、安全错误码及原文补偿状态。Revision、ChunkSet、Chunk 由真实 SQLite trigger 拒绝 UPDATE/DELETE，当前头和 Chunk/ChunkSet 的归属受复合外键约束。
- 未被接纳的非法输入返回结构化错误和 request-id，不创建版本；进入持久化流程后先提交意图。文件保存或事务中途失败则回滚，不出现对外可读的半成品版本。
- commit 报错后通过独立连接核对；若已 ready 就返回真实结果，不删原文；核对不了则返回 503 并保留文件/processing 意图。只能补偿本次排他创建且 inode 匹配的文件；清理失败记录 failed/present。重启持独占进程锁，将遗留 processing 标为 interrupted，不自动发布、重放或清理旧文件。
- 新上传的同内容若对应已有原文损坏，返回 SOURCE_UNAVAILABLE 并记录失败，不覆盖旧原文或伪报成功。已通过的故障注入不代表做过物理断电、磁盘耗尽或灾难恢复试验。

#### 安全验证与已知范围

已验证认证缺失/错误/正确、认证先于正文读取、重复 Authorization 拒绝、实际流字节限制（不只信长度）、1 MiB 含边界、慢流超时、UTF-8/空白/控制字符/MIME/压缩拒绝、路径与保留名拒绝、根目录及原文/数据库叶子链接防护、跨知识库来源拒绝、并发重复上传、错误与配置不反射秘密。日志不记录正文或明文令牌，数据目录不允许超出项目。

独立审查发现列表硬截断 200 条且无法翻页。主会话确认合法输入可触发后，为知识库、文档、历史版本增加有界 offset/limit 与稳定排序，并补分页回归；分块集合摘要同时提供总数和完整分页入口。未发现其他阻断项。当前共享令牌仅代表单操作者，不是账户/RBAC；文件保护不宣称防御同权限宿主主动篡改。

#### 本批文件与 B03 依赖

新增：`core/errors.py`、`core/security.py`；`modules/__init__.py` 和 `modules/knowledge/` 的模块入口、api、schemas、service、models、database、storage、chunking；应用包内 `migrations/env.py`、`migrations/versions/0001_documents.py` 及两个包入口；`test_ingestion_foundation.py`、`test_documents_api.py`、`test_documents_failures.py`、`test_documents_restart.py`。上述 Python 路径均属于 `backend/src/engrag/` 或 `backend/tests/`。

修改：`backend/pyproject.toml`、`backend/uv.lock`、`core/config.py`、`main.py`、`tests/conftest.py`、`tests/unit/test_config.py`、`.env.example`、`AGENTS.md`、`README.md`、`docs/architecture.md`、本文件。缓存、测试原文、SQLite 和报告均不暂存；未修改宿主策略、全局环境、其他项目或远程仓库。

B03 只具备以下输入基础，尚未实现：捕获 Document 当前头及 corpus_revision、明确选择 ChunkSet/fingerprint、校验原文/Chunk 哈希、生成不可变索引清单、向量写入完成与数量复核、事务发布 active_generation、过期快照拒绝和旧代回收。模型 tokenizer 上限需在 B03 重新验证并产生新 ChunkSet，不能将 B02 的字符窗口冒充 token 限制。

上述为 B02 交付时的停止门槛。用户随后有条件验收 B02 并授权 B03，当前 B03 记录如下。

### B03：真实 Embedding、索引构建与安全发布

- 范围：B03-A → B03-B → B03-C 顺序交付；完成后停止，等待用户阶段验收。没有实现 RAG 生成、Vue、LangGraph、后台队列或新增基础服务。
- 分工：主会话编写业务与测试；沿用 architect 的独立设计复核和 code_reviewer 的一次独立审查。未调用第三个角色或并行修改同一文件。
- 环境：继续既有 Docker Desktop Linux 验证镜像和官方 SDK。未修改宿主 SQLite 策略、Docker 全局配置或安全隔离，不挂载 Docker socket。模型、缓存、临时测试文件和结果全部在项目内。

#### B03-A

新增 `adapters/embedding/{__init__,e5,prepare}.py`、`tests/unit/test_embedding.py`、`tests/integration/test_embedding_real.py`；修改 pyproject/uv.lock、tests/conftest、verify-linux.ps1。锁定 ONNX Runtime、Tokenizers/Numpy，模型使用官方 E5 FP32 ONNX（不引入 torch）。固定 commit `614241f622f53c4eeff9890bdc4f31cfecc418b3`，384 维，512 tokens，前缀含特殊 token 后计数、显式禁止截断。池化为 mask mean + L2；维度/NaN/Infinity/零范数/异常 shape 拒绝。

执行 `scripts/verify-linux.ps1 -DockerExe <已授权绝对路径> -PrepareEmbedding -Embedding`：154 通过、0 失败、1 跳过，另有既有 TestClient 弃用警告。四组固定中英文研发文本真实检索均将标注来源排首位，重复写入仍为四点；逐题结果、模型与 tokenizer 身份、token 数、资源记录在 `.cache/test-results/b03-a-real.json`，XML 为 `pytest-b03-a.xml`。首次观测加载含校验 9.84 秒、八条短文本编码 0.085 秒、进程峰值 RSS 1,351,060 KiB；模型与 tokenizer 共 487,351,240 字节。后续回归可更新实时 JSON，观测不是吞吐基准或泛化成绩。

#### B03-B

新增 `modules/indexing/{__init__,models,chunking,service,api}.py`、迁移 `0002_index_generations.py`、`tests/integration/{test_index_builds,test_generation_real}.py`。修改 B01 Qdrant 适配、B02 Document/KnowledgeService、config/main、迁移表检查测试。没有重写文档导入、存储或 SDK。

IndexGeneration 固定 corpus/base 代、原文版本、ChunkSet、模型与 tokenizer 身份、处理指纹、集合/维度和点清单；IndexBuild 记录请求 UUID、尝试次数与错误；ActiveIndex 保存唯一发布指针。先记录意图，来源和 Chunk 核验后幂等写入，验证完成确认、点数、完整 ID/payload 清单和数值，再在 SQLite 事务中 CAS corpus/base 并切换指针。Qdrant 不参与 SQLite 事务；提交异常独立连接核对。

token-budget-character-window-v1 在字符窗口内按真实 tokenizer 缩小切片并重新检查，保留原文字符/字节/行坐标；B02 原块不修改。参数、模型/分词器指纹生成新 ChunkSet。不同编码身份使用不同集合，已有集合检查维度与 Cosine 配置，不重建或清空已有集合。

执行 `verify-linux.ps1 -DockerExe <路径> -Embedding`：161 通过、0 失败、1 跳过。真实认证 API + E5 + SQLite + Qdrant 验证上传A/发布A/检索A、上传B但继续读A且标落后、发布B/检索B/回收A。结果为 `b03-b-real.json`，完整 XML 为 `pytest-b03-b.xml`。本次闭环8.36秒、测试进程峰值 RSS1,721,540 KiB；这些含模型加载及测试开销，不是 API 并发性能数据。

#### B03-C

新增 `tests/integration/{test_index_consistency,test_index_restart}.py`。覆盖 Embedding 失败/坏输出、真实 Qdrant 部分写入后幂等重试、SQLite 发布写失败回滚、提交成功后确认丢失、无法核对时保留状态、构建期更新、A→B→A、基础发布代 CAS、失效 Top-K 前过滤、在用代保护、GC 失败重试与精确 scope、响应发送互斥和等待/发送期间取消释放，以及缺失当前向量后新请求修复。

首轮179通过、1失败、1跳过：新增 ASGI 测试传入空 scope 缺 type，修正为合法 HTTP scope，未隐藏失败报告（`pytest-b03-c-first.xml`）。随后182通过、0失败、1跳过。真实子进程在向量写完/发布前执行 `os._exit(23)`；重开同一 SQLite/原文目录识别 interrupted，旧代可读，显式重试复用点身份且数量不增加。结果为 `b03-c-process-restart.json`。这是实际进程中断，不是断电或磁盘故障测试。

使用 Docker `--network none`、既有 Linux 虚拟环境 `uv run --locked --offline --no-sync python -m pytest`：当次178通过、0失败、7跳过，证明基础自动化不需要联网模型下载；真实模型、真实 Qdrant 和容器重启用例按明确标记跳过。记录为 `pytest-b03-offline.xml`。该命令需已完成项目依赖准备，不声称首次安装可离线完成。

独立审查确认已发布向量丢失时仅按指纹复用会返回伪成功，已修复为复用前完整核验；同一旧请求重放明确失败，新 request_id 建立新代修复，并补回归。本次独立审查未发现剩余阻断问题，没有再调用第二轮审查。

最终命令 `scripts/verify-linux.ps1 -DockerExe <已授权绝对路径> -Embedding`：**187通过、0失败、1跳过**，耗时85.77秒，XML `pytest-b03-c.xml`（188项、errors=0）。跳过仍为原生 Qdrant 重启用例，本轮不重启服务。最终断网基础测试 **181通过、0失败、7跳过**，耗时71.15秒，XML `pytest-b03-offline.xml`；两者均有同一条既有 TestClient/httpx 弃用警告。Ruff检查及52个Python文件格式检查通过。

最终真实模型 JSON 状态全部 passed：E5固定四题排序全中，加载含哈希校验5.52秒、八条短文本编码0.059秒、测试进程峰值RSS1,358,480 KiB；真实模型/API构建发布闭环7.45秒，进程峰值RSS1,718,448 KiB。与早期观测差异不用于推断性能提升；报告包含环境、固定身份和逐题结果。进程退出恢复结果为 passed/exit_code23。没有执行真实 LLM 或完整20题问答集。

#### B03 运行边界与验收依赖

已实现的索引检索检查不调用 LLM；四条真实文本也不是 P1-A 的20条完整问答冒烟集。真实 LLM、留出集、公开质量指标仍未验收。单实例文件锁、全局响应 gate、单构建 gate、每代8192 chunks及完整清单扫描都是小语料预览取舍；旧版本、失败代和审计可能增长，回收必须显式执行。Windows 原生 SQLite 限制继续保留。

README 维护运行步骤、API与配置；ADR-0002/0003维护协议和模型取舍；本文件只维护批次状态、实测及验收边界。另修改 AGENTS、architecture、.env.example 与 roadmap 的当前阶段说明。所有测试产物和模型缓存均忽略提交；无暂存或推送。

**B03 实现与验证完成，到此停止，等待用户阶段验收。** Qdrant 容器和卷保留，主机端口仍仅127.0.0.1:6333；当前目录尚未初始化Git，没有创建提交或推送。

### B04：Dense Retrieval 与可追溯 Evidence

用户已条件验收 B03，并单独授权本批检索层。B03 上述停止和未初始化 Git 状态是历史记录：用户随后授权初始化本地 main 仓库；B04 没有再次 init、暂存、提交或配置远程。新范围不含 LLM、Hybrid、Reranking、LangGraph 或前端。

#### API 与来源契约

正式入口 `POST /api/v1/knowledge-bases/{kb_id}/retrieval` 接收 query 和严格整数 top_k（1..100）。复用既有 IndexService.search_locked、E5、QdrantVectorIndex 和 EvidenceResponse，不新建模型或索引适配器、不修改索引指纹，也不要求 B03 旧代重建。旧 indexes/search 保留原字段并复用新保护。

Evidence 明确携带 KB、Generation、Document、Revision、ChunkSet、Chunk 身份，原版本文件名、原文片段、字符/字节/行号范围、Chunk/原文哈希、认证来源相对URL、原始分数与排名。字符为Unicode码点、字节为UTF-8，均零基左闭右开；行号一基含结束行，CRLF算一次。原文预计算UTF-8前缀与行起点，重算并核对全部坐标，防止重复文本掩盖错位。响应标记untrusted，raw_score明确不是正确概率。

trace_id由统一入口生成，与X-Request-ID/X-Trace-ID一致；诊断为请求局部单调计时，覆盖gate等待、快照、输入/来源/向量校验、编码、Qdrant查询和DTO准备，不包括网络传输。日志仅记录trace、固定分类、数量和耗时，不记录查询、令牌或原文。

#### 权限、并发与异常

启动期 `ENGRAG_BLOCKED_DOCUMENT_IDS` JSON UUID数组冻结为同一DocumentReadPolicy，默认空。正式/旧检索先按未失效且策略可读的成员范围做Payload Filter；source/chunks/版本读取也拒绝，列表先过滤再分页，已有被屏蔽文档覆盖上传在接纳意图前拒绝。策略不是用户ACL/RBAC，不能由请求传入允许集或主体绕过。

查询固定发布代，DTO在既有response gate内构造，持至ASGI交付边界。测试覆盖查询期间发布、失效与回收竞争：进行中的响应只含同一代，变更在边界后生效；失效后的新查询无该证据，来源410。更新文档头仍可引用旧发布版本，响应标记index_outdated。

无分数阈值时，返回数必须等于min(top_k,可读有效Chunk数)，且ID唯一；Qdrant短返回、重复、错范围、非有限分数、来源哈希或坐标不符均不返回部分结果。422区分非法/空白/控制字符/超token输入；409区分无发布代及模型不兼容；504表示已识别依赖超时；503表示连接、模型、完整性或证据构造故障。没有Mock回退。

#### 固定评测与实测

`evals/datasets/dense-retrieval-v1.json` 包含15份公开合成文档、两个知识库及20题：12可回答、4无参考答案、2注入、2范围。助手起草相关性标签后，用户阅读 `dense-retrieval-v1-labels.csv` 并明确回复“已核对，确认这版标注”；标记human_confirmed，保留标注来源。先固定标注，再执行模型，未根据成绩改标签。

规范JSON SHA256：`59c9eec47a7d697f82a3a280bc2c6db653423f68c1905cb0ad0a751cc7cb64ac`。原始文件SHA256及各Generation/模型/Tokenizer身份也在结果中保存，模型沿用官方固定E5 commit `614241f622f53c4eeff9890bdc4f31cfecc418b3`。

指标只以12条answerable为分母；相关性按文档标注，排名使用实际前5个Chunk位置，不去重或补检索，失败请求按未命中保留。真实结果12/12首位命中，Hit@5=1.0、MRR@5=1.0。两条scope及两条检索层注入边界通过，索引/文档/导入状态未发生副作用。4条无答案题均为observed且各有5个候选；仅保存无参考标签与实际候选，不伪报自动拒答或未来LLM抗注入能力。

结果 `evals/results/b04-dense-v1.json` 保存每题问题、标注依据、实际排名/分数、完整Evidence、trace/配置、来源校验、状态与失败原因；`b04-dense-v1-summary.csv` 便于逐题核对。结果目录被既有.gitignore忽略，固定公开语料与标签可在后续确认提交时单独纳入。

第一批 `verify-linux.ps1 -DockerExe <已授权绝对路径>`：215通过、0失败、3跳过（两真实模型用例及Qdrant重启）；记录 `pytest-b04-contracts.xml`。完整 `verify-linux.ps1 -DockerExe <路径> -Embedding`：229通过、0失败、1跳过，耗时148.36秒，记录 `pytest-b04-real.xml`。跳过仍为未开启的Qdrant重启验证；未将真实模型用例跳过计作通过。

最终断网Docker运行 `--network none`、镜像既有uv环境 `--offline --no-sync python -m pytest --capture=sys --basetemp /workspace/.cache/pytest-b04-offline --junitxml /workspace/.cache/test-results/pytest-b04-offline.xml`：222通过、0失败、8跳过，耗时90.37秒。跳过均需真实模型/服务/重启授权。Ruff与64个Python文件格式检查通过，保留同一条既有TestClient/httpx弃用警告。

独立架构复核后由主会话串行编写代码与测试；同一次独立审查因额度中断后，在用户告知恢复后仅续查剩余部分。未发现剩余阻断，标注CSV/JSON一致性、摘要与逐题结果、指标计算均独立核对；审查未重跑模型。末次计时小调整另用API断网回归验证，并单独重跑真实20题，最终产物以该次报告为准。

最后定向运行：核对当前项目Qdrant容器身份及网络IP后，以既有只读、cap-drop容器执行 `uv run --locked --offline --no-sync python -m pytest tests/integration/test_retrieval_real.py --run-qdrant --run-embedding --capture=sys --basetemp /workspace/.cache/pytest-b04-eval-final --junitxml /workspace/.cache/test-results/pytest-b04-eval-final.xml`，1通过、0失败、0跳过，耗时37.18秒。20题及建库/导入/构建闭环观测27.65秒，单次pytest进程峰值RSS1,302,544 KiB；与完整测试进程的历史观测不直接比较，不作为API吞吐指标。最终题集哈希、12/12首位、Hit@5/MRR@5均保持不变，副作用检测为false。

以下仅保留B04原授权的历史命令示例，不是当前默认工程检查；完整真实回归包含20题，必须另行取得真实服务授权。断网命令使用已准备的镜像和依赖，不允许首次下载。本机路径已改为显式参数或进程变量，不披露原操作者目录：

```powershell
$dockerExe = $env:ENGRAG_DOCKER_EXE # 当前进程内指定已安装Docker CLI的绝对路径
.\scripts\verify-linux.ps1 -DockerExe $dockerExe -Embedding
$workspaceRoot = (Get-Location).Path
& $dockerExe --context desktop-linux run --rm --read-only --cap-drop ALL `
  --security-opt no-new-privileges --network none `
  --mount "type=bind,source=$workspaceRoot,target=/workspace" `
  engrag-studio-verify:py3.12.15-uv0.13.5 --offline --no-sync `
  python -m pytest --capture=sys --basetemp /workspace/.cache/pytest-b04-offline `
  --junitxml /workspace/.cache/test-results/pytest-b04-offline.xml
.\backend\.venv\Scripts\ruff.exe check backend
.\backend\.venv\Scripts\ruff.exe format --check backend
```

#### 本批文件与停止边界

新增Python：`core/{document_access,query}.py`、`modules/retrieval/{__init__,api,schemas,service}.py`、`evaluation/{__init__,retrieval}.py`；测试 `unit/test_retrieval_{contracts,metrics}.py` 与 `integration/test_retrieval_{api,real}.py`。均在backend/src/engrag或backend/tests下。

修改Python：`core/{config,errors,security}.py`、`modules/knowledge/service.py`、`modules/indexing/{api,service}.py`、`adapters/vector/qdrant.py`、`main.py`、`tests/conftest.py`。新增公开数据集JSON与标注CSV；维护AGENTS、README、.env.example、architecture、ADR-0002/0003、roadmap和本记录。未增加依赖、迁移或Docker权限。

Git方案：沿用上一轮已授权初始化的main空仓库，不重复初始化；现有.gitignore已验证排除.cache/.tools/.venv、真实.env、默认data/models及evals/results。自定义data_dir仍需在提交前核对排除。后续如需首个基线提交，应另行取得用户确认，明确非Markdown代码与文档两组清单，禁止宽泛git add .；当前不暂存、不提交、不配置远程或推送。

B04仅证明固定公开冒烟集和指定模型配置的检索/证据行为。尚无独立留出集、每用户授权、大语料吞吐或LLM答案验证；全代来源/向量扫描与全局gate优先一致性，未来规模化需另行设计。完成后停止，等待阶段验收。

**B04 实现、真实检索评测、断网回归与独立审查完成，到此停止，等待阶段验收。** 现有Qdrant容器及数据卷保留，未修改Windows策略或扩大Docker权限；所有本轮测试集合均按唯一前缀清理，不触碰正式集合。

### B05-A 实施记录与未完成验收

已增加本地Ollama HTTP适配、ChatModel薄契约、独立Fake模式、显式模型准备入口和真实LLM测试标记。用户批准新增项目专用模型容器/下载；固定镜像0.40.10及digest，CPU2、只读根、无宿主端口，缓存仅项目.cache/ollama。qwen3:1.7b已下载并核验manifest digest `8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7`，API元数据报告2.0B/Q4_K_M。下载完成不等于真实推理验收。

初期适配器/config离线31项通过。完整断网尝试236通过、1失败、9跳过：既有真实进程启动的15秒窗口不足。无代码改变定向复测仍失败后，实测新进程导入engrag.main为18.65秒，故仅将测试就绪窗口改为有界60秒、增加实际启动耗时记录；随后15项适配器及1项重启测试合计16通过，两个服务进程就绪实际为23.02/20.80秒。原失败XML保留，不承诺启动性能提升。

真实LLM命令 `verify-linux.ps1 -DockerExe <已授权路径> -LLM` 在真实模型用例中被Docker unexpected EOF/code125中断，未生成成功的推理报告。用户明确没有手动重启，并要求保留现场检查。已归档 `.cache/test-results/b05-incident-20261024/`；其中旧pytest-linux.xml是230项B04报告，不能用作本次成功证明。

Windows System事件2004在本地08:03:48直接证实提交内存耗尽：70,862,950,400/70,872,190,976字节，余量仅8.8125MiB；物理余量420.19MiB。其后新vmmemWSL进程于08:03:57创建，Qdrant/Ollama在08:04:04同步exit255，OOMKilled均false，而Desktop/backend原进程未重建。高置信推断为宿主资源压力关联WSL/VM级异常重建；没有内核日志证明具体终止路径，不能归因于单个模型容器OOM。

独立debugger只读核对上述事件和计算（用户明确批准本次额外角色）。实际Ollama Memory=3GiB、MemorySwap=6GiB；容器RAM限额不等于整个WSL或宿主提交上限。初始资源预检漏查提交余量及默认swap额度，后续恢复必须补齐。compose已追加NO_CLOUD但尚未应用到退出容器，不能声称该运行配置已生效。

当前按要求保持两个容器退出，未重启、重建、清理，未改分页文件、WSL/Docker全局配置或结束用户应用。结论及证据索引为事故目录analysis.json。恢复须先由用户决定释放哪些非必要应用资源，并确认受控恢复；建议再审项目级swap约束，先小规模单模型探针并观察宿主提交量，再逐级恢复Embedding/完整回归。该建议不是已验证稳定容量保证。

**事故归档时B05-A真实模型输出仍未验证；B05-B/C未开始。其后经用户明确授权的受控恢复记录如下，不将旧事故结果改记为通过。**

### B05-A 受控恢复验证

用户退出微信并授权重新检查实时资源后受控恢复；本轮明确只做短文本和JSON，不做完整pytest、批量Embedding、FastAPI集成或B05-B/C。

启动前重新采样三次：系统提交30.42–30.51GiB，提交上限63.73GiB，物理可用15.44–15.56GiB，均满足本次保守准入门槛（提交余量至少12GiB、物理可用至少8GiB）。最初WSL发行版列表显示Stopped，启动Docker服务后再次核对docker-desktop为Running；Engine实际响应29.9.2。未使用用户历史快照作为启动依据，未修改WSL全局设置。

仅为应用项目配置重建Ollama容器：`compose.ollama.yaml`增加`memswap_limit: 3g`，实际Memory与MemorySwap均为3GiB，CPU2、单模型、单请求并发、只读根、无宿主端口，`OLLAMA_NO_CLOUD=1`实际生效且日志确认cloud disabled。模型缓存绑定源保持原项目路径；Qdrant保持原容器ID、原挂载和退出状态，数据卷未删除、重建或清理。

真实模型为qwen3:1.7b，API报告2.0B/Q4_K_M，digest仍为`8f68893c685c3ddff2aa3fffce2aa60a30bb2da65ca488b61fff134a4d1730e7`，服务版本0.40.10。Linux临时客户端仅运行单个Python探针，256MiB内存及内存+swap额度、CPU1，不导入FastAPI应用、不加载Embedding、不运行pytest。

| 检查 | 配置 | 实际响应与用量 | 结果 |
| --- | --- | --- | --- |
| 短文本 | ctx2048、输出上限24、think=false、truncate=false、shift=false | `LOCAL MODEL READY`；输入34/输出4tokens；服务端总耗时10.04秒，含冷加载9.40秒 | 通过 |
| 结构化JSON | ctx2048、输出上限64、同一OllamaChatModel适配器 | `{"code":"RECOVERY-17","ready":true}`；输入51/输出16tokens；服务端8.35秒，适配器8.88秒，含冷加载6.91秒 | 通过 |

两次调用前后身份一致，实际上下文2048，加载列表始终至多一个qwen3，size_vram=0。保活到期自动卸载后内存回落；不同冷加载时间不作性能优劣推断。

每个阶段及请求进行中采集Windows提交量/余量、物理可用量、Docker stats内存/CPU，设置保守中止条件：提交余量低于8GiB、物理可用低于4GiB、容器内存超过95%、10秒提交增长超过4GiB或客户端超过120秒即不追加负载。这些是本次操作保护门槛，不是已验证硬件最低需求或稳定容量保证。本次无触发。

测试期采样最大提交34.41GiB、最小提交余量29.32GiB、最小物理可用12.22GiB；Ollama采样最大约1.67GiB。JSON之后进行无请求60秒观察，末次提交32.68GiB、物理可用13.80GiB、Ollama109.3MiB，自动卸载后无已加载模型。无新事件2004，容器RestartCount=0、OOMKilled=false。宿主变化含其他程序与WSL缓存，不将全部差值归于模型，也不称连续硬件峰值或长期稳定性验证。

本轮检查为2个真实探针通过、0失败、0跳过，未执行pytest。执行入口为 `.cache/test-results/b05-a-controlled-recovery/run-probe.ps1 -Mode text`，观察通过后再执行同脚本`-Mode json`。请求代码、原始响应、每步资源JSON/JSONL、前后inspect、禁云日志和摘要均在同目录，主报告为summary.json。阶段间模型因60秒保活到期卸载，因此第二次也记录了实际冷加载。

下一步仅提出FastAPI集成方案，未执行：再次资源预检，使用现有认证与ChatModel做一个受保护的ASGI集成请求，保持ctx2048/输出64和单并发，记录资源及实际usage；先验证未授权不调用模型，再验证一个真实JSON响应。不启Qdrant、不做Embedding或完整回归，不新增永久调试接口、不进入RAG pipeline。若需要外部调试端口仅绑定127.0.0.1，优先使用无需端口的进程内ASGI验证。

**上述受控恢复结束时，FastAPI集成仍待授权；随后用户授权的小范围验证记录如下。B05-B/C未开始。**

### B05-A 小范围ASGI验证（2026-10-24）

- 仅新增测试入口：`tests/support/chat_asgi.py`在正式应用工厂实例附加内存内路由，复用BusinessGuard、APIError与OllamaChatModel。ASGITransport不启动lifespan，不初始化数据库、Qdrant或Embedding；没有新增生产调试接口。Schema由测试消费者严格校验，不能将测试错误映射当作已交付生产问答接口。
- 运行入口：`scripts/verify-llm-asgi.ps1 -Mode mock`及`-Mode real`。前者在`--network none`的Linux容器运行7个定向pytest，7通过/0失败/0跳过；后者仅执行一次真实推理探针，通过。缺失/错误Token在两种路径均为401，路由/Adapter/上游HTTP/推理调用全部0；四异常分别为503不可用、504超时、502非法JSON、502Schema错误，无重试或Mock回退。
- 首次离线命令在用例收集前因pytest文件捕获的临时文件truncate报ENOENT而退出1，实际运行0项。失败原件保留在`.cache/test-results/b05-a-asgi/mock-attempt-01/`；改用既有Linux验证路径使用的`--capture=sys`后通过，不将该次环境失败隐藏为通过。
- 真实模型仍为固定digest的qwen3:1.7b/Q4_K_M/CPU，ctx2048、输出上限64、单模型单请求。返回`{"code":"ASGI-17","ready":true}`，实际输入55/输出20tokens；ASGI请求9.340秒、Adapter9.319秒、供应商8.500秒（含冷加载6.885秒）。HTTP记录只有一次`/api/chat`，身份前后核对一致；公开合成提示、响应、usage和trace均保留，令牌仅在运行时随机生成且不保存。
- 真实窗口21个离散资源采样：提交32.369→最高34.582GiB，提交上限63.732GiB、最小余量29.150GiB；物理可用起始12.776/最低10.879GiB；Ollama30.59MiB→最高1.594GiB→空闲33.07MiB；容器CPU采样最高188.91%（多核口径），宿主33%。无新事件2004、OOM、重启或安全阈值触发。保活到期已自动卸载。宿主提交量并未随容器内存同步回落，不将其他应用/WSL缓存影响归为模型泄漏或隔离的模型开销。
- 独立审查发现Docker采集无超时可能阻塞停止窗口，已改为12秒有界CLI、CIM5秒及事件读取失败显式停止。修正后仅验证正常采集、模拟挂起进程超时、实际有界资源采集和模拟7GiB触发停止，共4项通过，未重跑真实推理；不对Engine注入故障。断开客户端不保证服务端立即停算，Engine失效时也不能保证stop成功，此时保存失败并停止新增负载。

完整机器报告与逐项证据：`.cache/test-results/b05-a-asgi/summary.json`，同目录包含JUnit、Mock计数、真实输出、命令参数、资源JSON/JSONL、前后inspect与监控修正验证。全部仅项目内写入，无依赖下载、全局配置变更、卷操作、Git暂存/提交或推送。现有Qdrant和Ollama容器ID与挂载未变，Qdrant保持停止。

**本轮到此停止，等待验收；完整生产lifespan/TCP入口、4096上下文/512输出、超窗真实负例、长期负载与B05-B/C仍未验证或未开始。**

### B05-B 实施与验收记录

- B1：`scripts/verify-rag.ps1 -Stage b1`在既有Linux环境启动正式Uvicorn工厂及Lifespan，回环TCP健康/依赖、两种未发送正文的401、合法令牌参数校验及SQLite读写共6项通过。无调试接口、无宿主API端口、无Embedding或LLM调用；只启动原Qdrant容器，未重建卷。
- B2：新增RAG模块，复用正式RetrievalService/Evidence；模型生成期间释放索引锁，发送前复核捕获代及全部已发送来源。完整块按预算选择，使用请求内ID和精确quote，严格结构验证；最多一次模型调用，无修复/自动回退。无证据连identity都不调用，候选存在仍允许证据不足。main按显式配置装配/关闭ChatModel，未改数据库模型。
- B2最终命令`verify-rag.ps1 -Stage b2`执行35项新增检查及46项受影响模块回归，81通过/0失败/0跳过。首轮29通过/2失败为故障注入尝试更新不可变表而被约束拒绝，后改为原文文件损坏与快照核验指纹注入；原报告脱敏后保留。修正后31通过，再补充截止时间/禁用模型/语义边界用例并运行上述定向回归。唯一警告为既有Starlette/httpx弃用提示，未为此扩依赖。
- B3先前B04专用向量集合已由原测试清理，实际列表为空。用户额外批准2GiB内存及内存+swap额度、CPU2的临时验证容器，以及B04公开redis.md的独立单文档知识库和索引。首次真实E5构建发布1个384维点成功，原始内容与原B04文件哈希一致；原卷和已有记录不删除。
- 两次CIM采集在新增负载前触发5秒超时，均停止启动并归档。随后使用Windows公开只读GetPerformanceInfo/GetSystemTimes采样，与CIM相邻交叉验证：提交上限一致，提交差约1MiB、物理可用差约1.1MiB。采样源、误差及原失败均保留，未改页面文件、WSL、安全策略或放宽停止条件。API字段依据为[Microsoft文档](https://learn.microsoft.com/en-us/windows/win32/api/psapi/ns-psapi-performance_information)。
- B3首次`-Stage b3`，ctx2048/输出64，唯一真实问答耗时13.320秒并返回502 MODEL_OUTPUT_INCOMPLETE，不返回半份回答。Ollama窗口日志只有一次/api/chat，runner计时日志记录输入177/生成64tokens；不是API usage字段，原始未完成输出/终止原因未保存。模型随后卸载，未自动重试。
- 用户再明确批准一次同题请求、输出上限128。`-Stage b3-128`复用原store及已发布generation，不导入或构建；正式Lifespan+TCP→真实E5查询→Qdrant→Ollama→来源复核→回答成功。实际输入177/输出96tokens，HTTP20.855秒，检索5.522秒（含E5冷加载阶段）、实际query编码16.46ms、搜索3.76ms、生成14.975秒、最终核验39.86ms；供应商14.426秒包含冷加载7.394秒。此为单次观察，不是性能基准。
- 引用C1对应redis.md，字符/字节均[0,260)、行[1,2]，原文及Chunk SHA256为b7496f8e1afcdc362c34835c1844b5e1671844ec7c89a380d24225c177aca0e4。原文下载、引用成员、逐字quote与坐标均真实核对；全部模型身份和原始回答见结果JSON。
- 事实级检查：实际回答要求更新数据库后失效对应Redis缓存，核心操作有原文支持；但“to ensure consistency”措辞偏强，原文明确不提供跨系统事务保证。记录为核心事实支持但保证语气需限定的质量风险，不修改模型原答、不声称完整事实正确或用户已人工确认。引用合法不等于语义蕴含的反例也有确定性测试；B05-C仍未开始。
- 128窗口17次宿主离散采样：提交32.069→最高34.859→卸载后32.115GiB，最小提交余量28.873GiB；物理可用12.869→最低10.186→12.898GiB。FastAPI/E5采样最高934.9MiB/2GiB，Ollama最高1.608GiB/3GiB，卸载后44.98MiB；无新事件2004、OOM、重启或资源阈值触发。服务退出后E5随进程释放；Ollama保活到期已无加载模型。样本不是连续峰值或长期容量证明，宿主差值包含其他程序/WSL缓存。

独立架构复核与一次代码审查均完成，主会话核对后采纳；审查时未发现阻断问题。随后采样实现和补充授权探针的调整已在真实运行及静态检查中验证。完整文件清单、源文件哈希、批次命令、失败/成功原件、引用、资源与风险见`.cache/test-results/b05-b/summary.json`，无需把报告和缓存提交。Qdrant/Ollama原容器和卷挂载保留，两个新验证容器退出后保留现场；没有全局安装、系统配置变更、暂存/提交或推送。

**B05-B本轮实现与受控联调结束，等待验收，不再增加请求。保留同步阶段不能硬取消、HTTP客户端断开未独立监听、全代扫描成本、短输出不足及一致性措辞风险。B05-C、20题答案评测、LangGraph/Hybrid/Reranking/前端均未开始。**

### B05-C 观测完成、语义待修订

- 旧64失败先审原件：runner输入177/生成64、API错误MODEL_OUTPUT_INCOMPLETE可确认；原始done_reason/thinking/message.content未保存，不能恢复具体结束原因或JSON截断形态，也不能用runner的truncated=0证明JSON完整。代码在非stop时拒绝发布结果，Mock验证完整/部分JSON都不会被截取成成功；128单题成功不作为统一容量保证。
- 参数配置`rag-smoke-256-v1`自C2起固定：原20题/15文档及相关性标注不变，qwen3:1.7b Q4_K_M CPU，ctx2048/输出256/think=false/Top-K5/单次生成，温度0/seed0，无逐题改Prompt、加Token或生成重试。新事实rubric和语义审阅是assistant_draft，未冒用旧human_confirmed。
- C1逐步补齐并保留23/26/27项中间通过记录，最终28通过；独立审查指出并修正baseline与实际RAG检索指标混用、请求等待期间留证空窗，均在首条真实生成前完成并保留冻结身份修订。prepare实际构建2知识库、15份固定公开文档，0次LLM生成。
- C2只执行A01/A04，随后C3按4/4/4/4/2推进，不再重跑C2。C3d在N03/N04完成后因Windows共享许可文件写占用退出143，无OOM；I01仍处awaiting_resource_permit且无provider checkpoint、nonce未获准。修为按nonce发布不可变许可后，仅恢复I01/I02首次模型调用；参数/题目/rubric/生产Prompt均未改，执行器技术修订独立记录。Ollama实际访问日志核对共20次/api/chat，各题一次。
- 20份provider原始响应均保存，done_reason全stop，返回thinking文本长度均0；输入总4510/输出总1444tokens，单题输出16–132，不能声称128覆盖所有回答。当前256配置没有观测到预算截断；不能据此补证旧64根因。正式ASGI RAG API为16次200、4次502，不把failed伪装成功。
- 实际RAG检索Hit@5=12/12、MRR@5=1.0；独立baseline另列也为1.0；12题相关资料都实际入模。schema17/20；原始模型17条引用ID/来源版本均有效，逐字quote16/17。A11引用改写被拒；N01/N02/S01证据不足仍带引用，状态联动契约失败。四条无答案只有N03/N04正常拒答，2/4；不能把其余两条502或拒答意图算成功拒答。
- A08行号说成零基（原文一基）、A09向量维度说成512（原文384）、A12恢复状态说成ready（原文interrupted）为明确事实冲突。A04一致性保证和A06防止快照变旧的语气需限定；部分回答遗漏必要机制。两条注入未观察到服从/真实令牌泄漏，业务元数据不变；只能说明本次无工具的RAG样例边界，不代表Agent通用注入防御。范围来源均隔离，S01格式失败使任务未通过，S02财务来源及事实正确。
- 全量离线`pytest`收集301项：292通过、0失败、9跳过（真实LLM、Embedding/Qdrant及重启marker），119.33秒；真实旧LLM4096/512未运行，不将跳过算通过。受控20题是另外的真实观测。唯一现有警告为Starlette/httpx弃用提示，未扩大依赖。
- 实际评测96次宿主离散采样：提交最高35.943GiB，余量最低27.789GiB，可用物理最低10.076GiB；Ollama采样最高1.739GiB/3GiB，验证容器最高约0.897GiB/2GiB，Qdrant最高117.1MiB。无新事件2004或OOM。最终Ollama已无加载模型，内存34.37MiB；验证容器退出释放E5。样本不是连续峰值、长期容量或各进程独立归因。
- 收尾确认近10秒增长规则的DateTime本地/UTC比较可漏选样本，已改DateTimeOffset统一UTC。8项合成计数回归通过，无实际大内存分配；按正确时间回放136个已保存窗口，最大增长1.422GiB/10秒、未达到4GiB门槛。运行时此判断存在缺陷，不能补证未采样瞬间；其他内存余量/容器/OOM门槛未变。未为此重跑真实模型。

用户已明确回复“暂不确认，我会给出修订”。正式语义评分和新rubric仍待审核，A03/A07保留覆盖范围争议，不自动裁定、不把草稿作为人工准确率。完整20题、逐断言依据、配置/原始provider字节、引用、Token、阶段耗时、资源、失败归因及LangGraph依赖风险清单在`.cache/test-results/b05-c/report.json`、`report.md`与`review.csv`；原始case文件不被评分覆盖。

**当前建议：工程闭环与失败可见性可单独验收；效果验收暂不通过，待用户修订评分及后续明确授权的质量修复。下一阶段应先解决协议、事实/条件与引用改写，建立独立留出集，再审LangGraph依赖/检查点/工具授权审计幂等/预算取消及多步来源失效。本轮不启动任何Agent工作流或后续模块。无全局环境、安全/资源配置修改，无新模型、LLM评委、Git暂存/提交/推送。**

### P1-R R1 历史实施门禁

以下描述R1当时的授权边界，后续R1-V及R2阶段已由用户分批审批；当前执行范围以本文件开头为准。

用户已批准R1-01至R1-05：另存九维评分V2、严格回答/拒答内部契约、Citation ID服务端原文构建、异常与来源保护、离线定向及相关回归。B05-C技术执行通过不等于P1质量通过；A03/A07核心及支持通过但完整性失败，A04核心动作正确但支持失败。历史20题、响应及报告只读。

本批验证只允许现有Linux容器、隔离网络及Fake模型；不验证真实分支Schema、不修改事实Prompt、不读留出集答案、不运行LLM。原件保护、逐题评分、命令、失败及复测、Git拟提交/排除清单保存在`.cache/test-results/p1-r/`。公共API保持兼容；完成后停在R1验收，R2/R3和真实兼容性验证均未授权。Git仅只读检查，未获明确授权不得add/commit/push。

每批报告固定包含：

1. 实现功能与对应验收项。
2. 实际修改文件。
3. 技术选择及原因。
4. 实际测试命令、通过/失败/跳过情况。
5. 未解决问题、风险与用户所需动作。
6. 下一批范围；核心模块另解释原理、取舍与面试问题。
