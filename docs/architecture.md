# EngRAG Studio 总体架构

## 1. 范围与模块

本文描述已批准的目标架构，不代表所有模块已经实现。当前批次进度以 `../tasks/phase-01.md` 为准。

项目采用模块化单体，六周目标是单机、单操作者的研发预览版。一个后端应用、一个业务代码库，外接 Qdrant；不引入微服务或多 Agent 协作系统。技术选型依据见 ADR-0001。

| 模块 | 职责 | 产出与边界 |
| --- | --- | --- |
| M01 知识库与文档索引 | 接入、文档版本、分块、编码、索引发布、删除 | 可追溯证据；不生成业务答案 |
| M02 检索问答 | 知识库范围过滤、召回、上下文预算、生成与引用校验 | 回答与证据；复用 M01，不负责原文导入 |
| M03 工作流 | 有限节点、条件分支、工具路由、检查点与恢复 | 可解释运行记录；复用 M02，不重写 RAG |
| M04 研发分析 | 将需求与授权 Java 仓库、技术文档证据关联 | 代码定位、业务解释、方案和测试建议；不修改或执行仓库代码 |
| M05 效果评测 | 数据集、逐题结果、配置比较与回归 | 可复现证据；从 P1-A 冒烟集开始，不能用总分代替业务判断 |

调用方向为 M04 → M03 → M02 → M01 的已发布数据；M05 经正式业务入口评测 M02/M03/M04。

```mermaid
flowchart TB
    Client[Swagger / 后续 Vue 前端] --> API[FastAPI]
    API --> Knowledge[M01 知识库]
    API --> RAG[M02 RAG]
    API --> Workflow[M03 工作流：后续]
    Workflow --> RAG
    Coding[M04 研发分析：后续] --> Workflow
    Eval[M05 评测] --> RAG
    Knowledge --> SQL[SQLite 元数据]
    Knowledge --> Raw[应用管理的原文与快照]
    Knowledge --> Embedding[Embedding 适配器]
    Knowledge --> Qdrant[Qdrant 索引]
    RAG --> Qdrant
    RAG --> Embedding
    RAG --> Model[Mock / Ollama]
    Workflow --> Checkpoint[LangGraph SQLite 检查点：后续]
```

## 2. 运行与数据流

P1-A 允许只用 Swagger 调试，不要求 Vue 前端。默认 FastAPI 监听 `127.0.0.1`；所有 Docker 发布端口显式绑定 `127.0.0.1`。Qdrant 使用命名卷，不直接把 Windows 项目目录作为数据库存储卷。[Qdrant 官方本地部署说明](https://qdrant.tech/documentation/quickstart/)

P1-A 限定单 API 进程和单索引写入者；对同一知识库的发布、删除、查询最终输出和回收使用统一串行保护。其一致性协议见 ADR-0002，不将进程内锁宣称为分布式锁。

**索引流**：校验上传 → 保存不可变原文版本 → 按模型 tokenizer 分块 → Embedding → 写入未发布 generation → 验证向量可见 → 事务发布。相同来源、内容和处理指纹重复提交复用结果；失败不改变当前发布代。小语料先全量重建，不提前实现通用队列。

**问答流**：校验访问范围 → 捕获发布代和模型指纹 → Dense Search → 来源有效性复核 → 上下文裁剪 → 模型生成 → 引用复核 → 返回。无有效证据时明确不足；模型故障不静默切换 Mock；引用不能指向未提供给模型的内容。

**后续工作流**：理解需求 → 检索文档 → 只读定位代码 → 汇总证据 → 有限补充检索 → 方案与测试建议 → 引用检查。设置节点、工具次数、总时限和内容预算，不无限自循环。LangGraph 恢复可能重跑节点，检查点不等于副作用幂等。[LangGraph 中断文档](https://docs.langchain.com/oss/python/langgraph/interrupts)

## 3. 存储、替换边界与演进

| 存储 | 权责 |
| --- | --- |
| 原文与仓库快照 | 不可变内容来源；引用必须绑定具体版本 |
| SQLite | 知识库、文档版本、发布指针、构建记录及业务状态的依据 |
| Qdrant | 可重建检索索引，payload 包含知识库、generation、文档版本及来源信息 |
| LangGraph 检查点 | 后续执行恢复数据，不替代业务元数据或审计 |
| 评测文件 | 脱敏数据集、配置身份和逐题结果；实际运行输出默认不提交 |

业务数据库使用 SQLAlchemy，迁移使用 Alembic。LangGraph 本地检查点使用其 SQLite 实现并单独管理生命周期；不自研 MySQL checkpointer。多实例部署前重新评估持久化、锁、任务执行与恢复机制。[LangGraph 持久化文档](https://docs.langchain.com/oss/python/langgraph/persistence)

保留 `ChatModel`、`EmbeddingModel`、`VectorIndex` 三个薄替换边界；路由、业务规则、供应商适配分开，不建立万能 Repository、插件市场或事件总线。

## B02 已实现的数据接入边界

B02 只落地认证、原文和来源分块，不创建 IndexGeneration 或执行发布。六表关系为 KnowledgeBase → Document → DocumentRevision → ChunkSet → Chunk，ImportAttempt 单独记录每次已接纳导入的处理意图与结果。文档当前头、原始内容版本和分块配置分离；更换分块参数不创建重复内容版本，不覆盖旧分块。

令牌在 ASGI 入口、任何业务正文解析之前校验；原始文件流有实际字节上限和总读取时限。使用 UUID 文件键、受控目录描述符、O_NOFOLLOW 和排他创建，不用上传名拼物理路径。元数据使用 SQLAlchemy 和包内 Alembic 迁移，SQLite 外键、唯一约束及不可变触发器保护归属和历史；只允许一个持有数据目录进程锁的实例。

原文准备与数据库没有跨资源事务，因此先提交 ImportAttempt，再准备新原文，最后单事务提交版本、分块、当前头与 ready 状态。提交异常先独立核对结果，不能直接删除文件；无法核对时保留意图供恢复。恢复只标记 interrupted，不重放未知操作。准确协议、实测与 B03 所需输入见 `tasks/phase-01.md`；接口与配置见 README。

MySQL 在出现团队写入和集中数据库运维需求后评估；Redis 与成熟任务框架在导入需要自动恢复、取消、长时执行或并行时评估。Hybrid 与重排通过固定样例对比后决定是否默认开启，不先承诺收益。P1-B 只强化当前系统；M03/M04 按路线另行设计验收。

## B03 已实现的索引边界

Embedding 使用固定官方 E5 FP32 ONNX/Tokenizers，运行时仅本地文件；身份覆盖模型/tokenizer 文件哈希、前缀、池化、归一化、维度、长度限制及运行配置。按 token 预算生成新 ChunkSet，不覆盖 B02 字符分块。IndexGeneration 固定语料序号、基础发布代、文档版本/ChunkSet 清单、模型、集合映射和处理指纹；IndexBuild 保存请求幂等身份、尝试次数和错误；ActiveIndex 是 SQLite 中唯一发布指针。

全量快照的原文及来源先核对，Qdrant 按固定 scope 幂等写入并检查完整 point 身份、来源 payload 和数值。事务发布比较 corpus_revision 与基础 active 代。提交结果不确定时独立连接核对；不据此删除向量。发布前外部工作不占 SQLite 长事务。跨存储协议及回收见 ADR-0002，准确状态、接口和验证入口见 README/阶段记录。

旧发布版本不因新文档头而失效；显式文档失效通过数据库标记与语料序号生效，检索在 Top-K 前按有效文档范围筛选，并复核来源。全局响应 gate 与写锁按固定顺序保护发布、导入、失效和回收；固定代证据持 gate 至 ASGI 响应边界，取消请求等待同步准备完成后释放，发送阶段有 30 秒界限。单实例文件锁继续阻止多进程共同占用数据目录。B03不包含 RAG 生成、自动恢复队列或多 Agent，后续生成边界见B05。

## B04 检索与 Evidence

RetrievalService是既有固定代查询内核上的薄DTO层，不重复模型、索引或生命周期。正式检索与旧检查入口共用范围、来源校验和response gate。Evidence固定版本文件名、原文坐标/片段/哈希与来源URL，返回原始Cosine分数；其可信性由范围和原文复核建立，分数不代表答案正确概率。原文坐标按UTF-8前缀和真实行起点校验，无阈值的短返回或重复候选直接失败。

服务器启动配置的文档拒绝清单同时用于检索前过滤及来源/版本读取，是单操作者全局限制，不是用户ACL。客户端无权限主体或允许集参数。请求局部trace与计时贯穿响应准备，不将原文或查询正文写入日志。接口、坐标单位和错误分类以README为准，固定题集与实测以阶段记录为准。

## B05-B 生成边界

真实ChatModel使用明确准备的本地Ollama，运行时不拉模型、不启用云端或自动回退Fake。模型manifest摘要、服务版本、量化、模板/系统配置与调用参数可追溯；项目模型服务不发布宿主端口。客户端单并发、异步有限调用，取消关闭连接但不宣称可证明服务端已停止推理。

问答复用正式RetrievalService与Evidence：短持gate捕获→释放gate生成→重取gate复核原Generation及全部送入模型的来源→持gate发送。新active发布本身不废弃旧快照；失效、拒绝策略、GC或来源损坏必须终止，不自动换代挽救旧回答。快照身份包含不可变generation字段的指纹；最终核验在IndexService内复用原文、Chunk和向量清单校验，不再次检索或编码。无数据库模型变更。

完整Chunk按原始排名去重并装入保守UTF-8准入预算，超大块不截断，引用别名仅分配给实际进入prompt的证据。使用JSON将不可信文本与系统指令分开；无工具执行能力。一请求至多一次模型生成，无自动修复或重试。answered必须有本次引用及精确原文quote；insufficient_evidence不携带猜测性答案。精确quote及引用成员检查不等于事实蕴含，响应以support_assessment明确此边界；真实20题及事实级人工核对留在B05-C。

统一截止时间覆盖锁等待、检索、身份检查、模型等待与最终发送前校验；发送预算不超过剩余时间和30秒。同步磁盘/SDK/CPU阶段只能在边界核对超时，不能承诺物理任务准时终止。生成期间不持索引锁；取消后的初次线程自行释放锁，最终响应沿用EvidenceResponse的非放弃线程清理。尚未实现Uvicorn客户端断开自动取消的独立监听，不把Task.cancel测试描述成该能力。

## B05-C 评测与剩余质量边界

评测旁观器仅用于固定SHA的公开合成语料，包装现有HTTP transport/stream原样传递，不提前读取、不重试。记录请求安全白名单、响应原始字节/SHA及完整/部分/超限状态；请求开始即checkpoint，实际令牌命中则只保留脱敏件及原始SHA。默认生产调用不启用该记录。评测包装原检索和选块函数，仅旁观实际候选和选中身份，不依据另一次检索的相似文本推断入模来源。

原相关性标注、新事实rubric和逐断言评分分别管理。schema、引用ID、逐字quote、来源版本、事实支持、问题覆盖、拒答、注入和范围隔离独立记录；语义草稿必须由用户核对，不能用关键词或引文存在冒充蕴含判断。20题是已反复使用的冒烟集，不能证明企业语料泛化。

B05-C当时使用的历史V1 ModelAnswer在Python validator中检查状态联动，发给模型的静态Schema没有完整表达“证据不足必须空答案/空引用”。当时实测三例模型违反此契约后被API正确拒绝，后续联合Schema的兼容性需另行验证；当时不能断言换Schema必然改善。行号/维度等即使引用正确仍可能答错；添加Graph、Hybrid或重排不能代替这些事实质量问题的验证。当前协议与验证状态见本文后续带日期说明。

## P1-R R1 契约升级

上述ModelAnswer保留为历史V1评分专用；R1将生产协议改为Pydantic状态判别联合。answered必须有非空answer和1–5个citation_ids，insufficient_evidence分支仅有status，所有额外字段禁止。只有合法拒答映射到原公共API空answer/citations。内部schema_version升级为rag-answer-id-v2；R1当时只迁移Prompt协议描述，保留原短句要求，不做质量调参。当时尚未验证Ollama对oneOf/discriminator等关键字的兼容性，此处保留为R1历史背景。

Citation Builder仅用本次实际入模ID映射，在校验KB、Generation、Chunk文本哈希和坐标长度后复制完整Evidence.text；不从模型接收原文、路径或链接。原索引服务仍在原快照下复核全部入模来源、权限及存活状态，并持原有gate直到发送；没有修改索引数据模型、检索策略或新增跨库事务。来源真实性与事实蕴含继续分别评测。

评分V2独立于历史V1函数，保留case/provider原件及审阅哈希。核心正确、完整性、事实支持、协议、引用、交付、拒答、泄漏及注入服从分别记录；部分及待审留在适用分母，NA单列，严格联合不得靠省略失败题或只检查引用通过。

## 2026-10-25 后续状态

生产Prompt为`rag-untrusted-json-id-v3`，允许多句或简短分项回答，要求覆盖问题各部分并保留数值对象、单位、计数基准、否定、条件、例外和状态关系；不再强制单个短句。内部Schema仍为`rag-answer-id-v2`，Citation Builder、正式检索及来源有效性保护保持原有边界。

R1-V已在Ollama 0.40.10、qwen3:1.7b/Q4_K_M/CPU的固定配置下执行4个输入，观察到分支输出、Pydantic及引用校验可安全交付；这不证明供应商完整实现全部JSON Schema关键字，也不证明事实质量通过。R2-F实验执行已验收，但未证明严格质量改善，P1回答质量最终验收仍未通过。

P1本地工程基线整理已验收，独立目录默认回归588通过、0失败、14跳过；真实Git干净克隆和远程GitHub Actions仍未验证。当前仅整理许可证、文档和候选清单，首次Git暂存、提交与推送未获批准。R2-G模型能力实验尚未执行，R3与P2尚未启动。历史派生报告覆盖例外以[阶段记录](../tasks/phase-01.md#历史异常记录)为准，不将原始模型响应审计结果泛化为所有历史文件均未改变。
