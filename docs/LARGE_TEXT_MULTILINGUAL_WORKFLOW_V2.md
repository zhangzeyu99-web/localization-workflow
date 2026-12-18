# 大文本多语言工作流 V2

## 短控件与表头

- 兼容已知类型后接半角或全角冒号、竖线的场景说明；例如 `dialogue: scene 8` 在请求中拆成 `text_type` 与 `type_detail`，原始绑定保留。正文对白、旁白走叙事校对；简介、章节标题、提到对白的按钮不据场景词误分。显式场景以同文件同页为界。
- 紧凑 UI 和明确的界面标题在初译前按语种传 `ui_length`，有稿时再量可见字符；首校 KEEP、二审 ACCEPT、REVERT、REVISE 均核最终选文。保留软提示和既有豁免，模板分槽还原整格再验。短译不随意改长，不能靠截字或插换行过关。章节标题、剧情、玩法说明不套按钮预算。
- 计数、限购、玩法、付费非必要时少写几个词。中文主源命中明确句式才附 `gameplay_facts`；区分限购周期错误与缺失、参与与获胜、必得与概率、单选与全得、兑换方向、失去机会与扣除物品。“新卡”不足以证明“未拥有”时列 `semantic_card_eligibility_unverified`，核实或保留限定，不自动替换。未覆盖的语言、复杂条件及多义缩写仍需逐句审校，规则没命中不代表合格。
- 场景说明不触发重译；类型中明确的“不重译”优先。对白二审的盲读依据须对应最终选文。额外命中的对白可能增加审校量。

- V2 首校和二审传输副本的 `ui_length` 包含各目标语可见字符数、预算、软硬策略及二审建议长度。仅对紧凑文案启用，排除片段和叙事；不传给盲读。候选改写超过硬限时反馈本格，不擅自截断。可见字符预算不代表客户端实测宽度。
- 完整术语目标译名命中后，正式 QA 才排除其内部的人名冲突。独立提及仍需核对。普通词沿用首次匹配规则。
- 表头在大小写归一前区分业务 ID 和印尼语 `id`。双大写 ID 核实连续序号和右侧业务键，旧东南亚表另查 TH/VI 和内容特征。重复语种列或业务键歧义需核实，不得按物理列猜写。

## 编辑取舍：精简、对白与已确认案例

- 限内也检查重复主语、套话和确知的同屏重复。保留合适短译、玩法条件及原有语气；单纯减少字符不算改进。按实际成品核查，`copy_decisions_by_role` 分用途记录保留、改短、改长及等长修改，不是评分。
- 同场对白只取能可靠定位的相邻话轮，盲读只看目标语和说话人关系，不给原文答案。邻句是参考稿。带 `target_neighbors` 的二审需结合盲读说明回应、铺垫、语气等是否保留（`interaction_preserved` 和 `interaction_reason`），选回原稿也核对。无可靠相邻话轮不强配；不新增全量审校轮次。复查 `proofread_apply_summary.json` 的 `dialogue_effect_cells` 时，区分连读数量与实际修订数。
- 仅同一工作簿、页、场景内，物理行连续且唯一的明确对白可带入相邻译文。兼容已知 `dialogue: spoken game line in scene <id>, ...` 头，不从场景描述猜用途或补说话人。判断基于当前草稿，相邻行后来有实改时核对最终对话。

### 可选：复用已确认的研发改稿依据

只在已有稿校对需要时给 `run --task-mode review` 或 `prepare-pack --task-mode review` 增加 `--lqa-evidence <本地 JSON> --lqa-scope <项目@版本@地区语言>`。无证据时不传，不增加填表要求。使用 `lqa-context-v1`（`schema`），`scope` 必须和参数相同，指定 `lang`、`workbook` 文件名、`review_revision`，`writeback_approved: false`、`observations: []`。只接收 `editorial_cases` 数组，不导入视频观察或扩展写回权限。不同输入工作簿不能重名。

- 每例只在 `confirmed` 和 `reusable` 均为真时绑定。指定改前稿 `before`、用途 `text_type`、同屏 `screen` 或对白同场 `scene`；`origin`（已确认稿）与 `apply_to`（另一待校稿）分别按 `sheet/key/row/cn/target` 核对当前两行。仅同册同页、同类用途的现译，定位冲突或值已变则重新核实。
- `kind` 与 `lesson` 对应为 `layout / omit_repeated_label`、`function / preserve_conditions`、`style / keep_spoken_effect`。只给指定语种传原则和反例，不传改稿答案，不改词表，不产生写回权限。源文变化、可疑改短及未经确认的案例只统计。查看 `prepare_stats.json` 中 `lqa_reference_counts` 的 `editorial_bound` 和 `editorial_not_applied`。

- `text_type` 使用拆分后的小写类型头；英文主源和双源还要在两边分别提供当前 `reference_en`。绑定示例见 [范围验证](../tests/test_localization_context.py)。地区葡语必须明确区分 `pt-PT`、`pt-BR`。
- 离线比较：`scripts/run_quality_harness.py <标注.json> --review-predictions <答复.json> --json`，用唯一名称对齐 `review_cases` 与答复列表，见 [用例](../tests/test_editorial_p1.py)。替代译法未获确认时待复核，不按字符降幅验收。详见 [短译取舍](readability-abbreviation-gate.md)。

## 分批只补空

原生批次完成后，使用 `scripts/run_large_text_multilingual_runner.py stage-order --input <原表> --manifest <批次一> --manifest <批次二> --target-langs EN,IDN --term-base <术语表> --work-dir <项目_work内新目录> [--edits <定稿.json>]`。只接受同项目、中文主源、同名单页、业务 ID 唯一、各批目标互不重叠的任务。已存在的非空译文原样保护，不处理改译任务。

- 定稿 JSON 以 `changes` 数组逐格列出 `id, cn, lang, before, after, reason`；可选 `output` 只填 xlsx 文件名。旧五列改动数组必须随附完整 `expected` 矩阵。已落地的改动不重复计入后校。
- 核查批次版本、缓存和 Excel 回执；旧批次缺回执时实际普通模式读回。过期回执、未决审校、缺格、校订前值漂移、合并中输入变化均停止。通过缓存、成品目标及非目标、Excel 值和公式核验后只生成工作候选。仍须实际排版、项目门禁、正式 QA 和交付验收。
- 用 `measure --manifest <路径>` 只读核对本批中转日志。空 `reset_exhausted` 不新增请求；空发送、缺回执或无效记录不得认定为完整用量。返回的 token 仅为实收统计，不推算实扣。

## 稳定 API 执行补充

翻译、逐句校对和独立二审统一由中转 API 执行，不消耗正文处理的 Codex 订阅额度，不自动回退 subagent。总并发默认4、最多5，跨语言和角色共用；新增 `--task-mode review`、`resume` 和独立校对/二审配置。失败分类、逐格重试、任务锁、费用边界和验收见 `RELAY_STABLE_EXECUTION.md`。

V2 默认一审及二审批量上限 50。多语可并行时，已完成一审的语种优先使用空闲 worker 启动二审。直连 Keep-Alive 只复用连接；断连后的 POST 重试由同一个中转预算调度。

`--audit-policy all` 是默认值，要求全量独立二审时必须使用它。`risk_tiered` 只在明确允许抽检时启用，低风险 KEEP 未抽检格会单列为自动接受，不能计作模型二审。`--retranslate-marked` 只在 review 中显式启用，仅重译正向状态或显式标记的行；以当前中文为主，不传旧译、旧英文或历史种子，其余行保留原有源模式与原译基线。

动作或否定、长文或多行、已标注的剧情/公告和明确重译行即使一审为 KEEP，也必须独立二审。`audited_cells` 含复用的合格二审结果，不含自动接受；`controller_decided_cells` 含两者。准备任务时识别“校对状态”和确切的备注标记；“无需重译”等否定优先。上下文压缩须保留必用术语规则；新增、移除或调整内部引用标记在模型结果和成品读回时均拦截。

## 效率与未完成回报

按 `RELAY_EFFICIENCY_AND_REPORTING.md` 读取分阶段验收量估计剩余时间，首轮未完成和约定检查点均报告原因与下一步；不可控等待单列。初译后缓存预检用于提前发现可读性/UI/系列问题，最终预检硬阻断未清零不得导出。XLSX 采用按行分组精确写回；全部正式质量和 Excel 验收门禁保留。

## 适用范围

满足任一条件时使用本流程：目标语言超过 4 个、多 workbook 交付、唯一文本超过 5,000 条，或用户明确要求全量逐句/深度校对。

新译使用 `--task-mode translate`（默认），要求本次目标格为空；已有译文深校使用 `--task-mode review`，保留当前译文并默认全量审校。review 的空译在 API 前报告，按另行明确的补译范围处理；不得为适配入口清空目标列。仅基础 QA 的已有译文继续走普通 CLI，不误用 review 扩大深校范围。

## 一键入口

下面是空目标格的新译示例。已有译文深校沿用输入、术语和项目说明参数，加 `--task-mode review`；只读 `prepare-pack` 是新译分包，不用于准备已有译文 review。

任务要求术语完善或发现词典外专名时，先按 `GLOSSARY_ENRICHMENT_WORKFLOW.md` 执行提取、裁决、补译与验收。下面正文命令增加 `--glossary-receipt <receipt.json>` 并引用更新术语表；未决候选或任一输入哈希漂移均在翻译API前中止。旧任务不触发时保持原调用兼容。

```powershell
python scripts\run_large_text_multilingual_runner.py run `
  --input "<语言表.xlsx>" `
  --input "<UI表.xlsx>" `
  --term-base "<术语表.xlsx>" `
  --history-dir "<历史交付目录>" `
  --target-langs "EN,IDN,DE,FR,ES,PT,RU,IT,TR,TH" `
  --task-dir "<任务目录>" `
  --relay-config "<relay-api-config.json>" `
  --batch-size 60 `
  --workers 4 `
  --proofread-batch-size 30 `
  --proofread-workers 4 `
  --proofread-mode full
```

若非英语目标语言需要参考已校对英语，加 `--source-mode cn+en`；只有英语逐行完整并明确作为主源时才用 `--source-mode en`。英语参考会进入唯一文本签名、API 请求、checkpoint 和深校请求，英语变化后不会复用旧缓存。完整契约见 `BILINGUAL_SOURCE_REFERENCE_WORKFLOW.md`。

项目已有含义说明/风格 prompt 时，`run` 与 `prepare-pack` 显式加 `--style-hint-file <项目私有说明.txt>`（UTF-8，支持 BOM）。实际文本进入初译、reviewer、auditor 的 context，包含结构化纯文本槽；`文本类型/文案类型/text_type/TextType` 显式列一并传入。run 保存说明内容，resume 在 API 前核对；缺失或改动须先解决输入绑定，不能绕过快照。无说明时保留原调用兼容，不自动遍历或猜选项目文件。

名称语义检查复用现有深校：明确名称/称号类型、整行术语名称分类或显式名称风险标记进入中心词、修饰对象、虚构实体和目标语自然度核对；sampled 也包含这些明确风险。不把所有短词视为称号，不将 `of` 或任何合法语法列为黑名单。KEEP 也须审查；名称的 source/final 复述、关系检查与目标盲读绑定实际选定文本（包括 REVERT）。二审换词只为该格补盲读及再审一次，再次变词走既有有界失败重试，不加全表第三轮。

`glossary_exact` 的主译禁止静默改写或静默恢复。纯风格建议由 auditor 明确选回正确 current；源义与词典有冲突则报 `glossary_semantic_conflict`/未决项阻断交付，按 `TERM_CHANGE_DELIVERY_SYNC.md` 裁决、更新实际词典和已授权引用。词典变化后沿用输入快照保护，以新的范围任务目录复核受影响词条，保留旧 checkpoint。此门禁不授予任意改名，也不证明模型能识别所有未知错译；未启用深校时不会自动增加模型审校轮次。

共享 API 策略版本以 `utils/localization_quality_policy.py` 的 `QUALITY_POLICY_VERSION` 为准，后续显式续跑会按现有策略作用域隔离旧请求结果；已完成任务仍按现有成品验收路径返回，不自动重开。普通 harness 的明确名称缓存另绑定当前实际术语分类及命中快照，普通未分类短提示不按名称策略失效。

只准备分包、不调用 API：

```powershell
python scripts\run_large_text_multilingual_runner.py prepare-pack `
  --input "<语言表.xlsx>" `
  --target-langs "EN,IDN,DE,FR,ES,PT,RU,IT,TR,TH" `
  --work-dir "<任务目录>\_work\large_text_multilingual"
```

## 实际执行图

```mermaid
flowchart LR
  Z[飞书长表整表导出、revision 与内容留档] --> A[只读抽取本地源表]
  A --> B[历史交付与精确术语复用]
  B --> C[唯一文本去重分包]
  C --> D[API 并发翻译与批次断点]
  D --> E[缓存级确定性 QA]
  E --> F{是否明确要求深校}
  F -- 否 --> I[写回前演练]
  F -- 是 --> G[审校建议]
  G --> H[主控二次审计与最终缓存 QA]
  H --> I
  I --> J[精确 XLSX 目标单元格写回]
  J --> K[普通打开、样式索引和交付读回]
  K --> L[QA 摘要与复盘指标]
  L --> M[核对 revision、分块回填飞书并在线读回]
```

## 性能策略

- 分包只顺序读取一次 workbook；源行和唯一文本分开记录。
- API 只处理历史交付、精确术语未覆盖的唯一内容。
- 初译续跑先在同一模型/提示词/语言作用域内按文本、上下文、术语签名读取已有请求结果，再处理当前批次；改变批大小不重新调用已完成请求，源文或上下文变更只补对应请求。冲突缓存明确报错，不静默挑选旧译。沿用现有批次文件，不增加一套任务或缓存服务。
- 中文源为 JSON 或包含 3 个以上技术标签时，runner 由程序解析结构并只把可读文本槽交给 API；模型不接触、不返回 JSON、`<@n>` 或标签，程序按原路径、原标签顺序重建。结构重建不一致立即失败，不降级为整段重译。
- JSON 完整性由共享门禁覆盖初译响应、KEEP/FIX、控制器 ACCEPT/REVISE/REVERT、旧 checkpoint 复用、最终缓存和实际 workbook 回读。必须完整解析整格，保持源容器路径、固定值和逐叶技术 token；尾缀、多根、截断、未转义引号、重复键、非标准常量和结构漂移均阻断。REVERT 必须检验实际回退到的 `current`，不能使用建议或响应中的 `final` 代替。校验失败进入既有失败/重试路径，未修复不得写回或交付，不能解析前缀、删内容或回退坏稿凑通过。
- 翻译批次与深校批次独立配置。默认初译 `60 × 4 workers`，深校 `30 × 4 workers`；所有 API 角色受 `--api-concurrency` 共同限制，最多5。根据模型限流调整，不用放大多语言响应换取表面上的少批次。
- 深校按单一目标语言分批，避免一个响应同时承载多语言结果而截断；初审及二审均按语言和实际语义输入逐格复用，改变批大小后只补缺失单元。审校键保留当前语言的译文及关联话轮、源文、显式英语参考和术语约束；无关语种变化不牵连其他语言。二审另绑定建议、理由及语义证据要求，不把不同建议当作旧审计复用。
- 旧批次缓存不删除：相同输入和原批次能验证时继续复用，再补逐格绑定供后续续跑。缺绑定、冲突或未决/语义校验不合格的结果不能作为已通过缓存。
- OpenAI-compatible 传输将批内重复的场景、话轮和术语证据放入 `shared_contexts`，行内用 `$context_ref` 引用，模型递归解析完整内容；不截短或摘要化证据。分包按共享后的体积判断，最大行数和原 smoke 不变；发生引用字段冲突或不能减少体积时原样发送。未采用此传输的自定义客户端仍按原始体积分包。请求/审校键和模型响应格式不变，初译、KEEP/FIX 二审及确定性 QA 的覆盖要求不变。
- reviewer 对 `KEEP` 省略重复译文时，以当前译文补齐 `suggested`；`FIX` 缺少新译文仍是校验失败，不能降低审校覆盖门禁。
- 初审/二审响应局部失败时，已验收单元立即写入原 checkpoint，仅重发失败或缺失项，并附具体 `validation_feedback`，最多三次；相同失败反馈重试后没有进展即提前停止，不原样重复第三次。重复键的单元不接收；额外键或不可绑定对象必须先纠正，不静默丢弃后称覆盖完整。失败退出仍可复用已验收项，不增加模型阶段，也不降低全量审校和独立二审要求。
- 同一任务目录只允许一个主进程；`task.lock` 覆盖准备、翻译、校对、导出，旧 `proofread.lock` 继续保护单独深校入口，防止共享 checkpoint 重复调用。
- 翻译、深校建议和二次审计允许受控并发；XLSX 只在最终缓存 hard blocker 为 0 后写一次。
- 深校建议不能直接修改 workbook。API reviewer 输出建议，独立 API auditor 二审后由主控校验并进入最终缓存；不启动或回退 Codex subagent。
- 已有建议短译的精简校对按 `readability-abbreviation-gate.md` 执行：当前译文绑定建议短译，reviewer 只修误导或确实不通顺，auditor 回退无必要补词；修改量与字符变化对建议短译计算。合理省略不按逐词漏译处理，数字/机制/技术门禁不降低。
- 审校策略版本升级至 `review-v7-existing-short-baseline` / `audit-v10-existing-short-baseline`，显式续跑时隔离旧标准的 review/audit 结论；历史 checkpoint 保留，不自动重跑已完成任务，初译缓存不受此策略版本调整影响。
- 结构化长文本的 reviewer 和 auditor 同样只审纯文本槽；审计通过后由主控回填到当前目标结构。已经通过 QA 的原行/语言保持不变，不能因少量失败项推翻重跑。
- `sampled` 模式审全部高风险唯一文本，并按稳定签名抽取 10% 低风险唯一文本；`full` 模式审全部唯一文本。
- 过程 JSONL、checkpoint、manifest、日志和复盘指标都留在 `_work`；交付目录只包含成品 workbook 和 `QA摘要.xlsx`。

## 失败恢复收口

中断后先读 `status --manifest`，确认原主进程已退出，再用 `resume --manifest` 复用保存的配置与 checkpoint；不得重复启动整批或清空 `_work`。解决失败原因后才显式使用 `--retry-failed` 重开耗尽预算的失败格。源表、术语或项目说明变化需新建范围任务目录，保留旧凭据；已完成任务只验成品，不自动重译或重导出。

```powershell
python scripts\run_large_text_multilingual_runner.py status --manifest "<manifest.json>"
python scripts\run_large_text_multilingual_runner.py resume --manifest "<manifest.json>"
```

API 返回截断等异常如果已通过缓存补齐继续完成，不得让 manifest 永久停留在 `api_translate_failed`。只有 final cache-lint、深校摘要、apply-dry-run、交付目录和 readback 全部存在且通过时，才运行：

```powershell
python scripts\run_large_text_multilingual_runner.py reconcile `
  --manifest "<task>\_work\large_text_multilingual\large_text_multilingual_manifest.json" `
  --final-cache "<task>\_work\large_text_multilingual\final_cache.jsonl" `
  --final-cache-lint "<task>\_work\large_text_multilingual\final_cache_lint.json" `
  --proofread-summary "<task>\_work\large_text_multilingual\proofread_summary.json" `
  --apply-dry-run "<task>\_work\large_text_multilingual\apply_dry_run.json" `
  --readback-gate "<task>\_work\large_text_multilingual\final_readback_gate.json" `
  --delivery-dir "<task>\交付目录" `
  --reason "provider response truncated"
```

命令会保留原失败状态和原因，登记验证证据，生成 `recovery_retro.json`，再把关键阶段收口为 `done`。任一门禁未通过时拒绝收口。

## 飞书长表离线优先

1. 解析 Wiki 到真实 sheet token，读取当前 revision。
2. 整个 workbook 导出到 `<task_dir>\_source\`，记录 revision、下载时间、源路径、sheet 和原始内容快照。不另生成交付哈希清单；工具内部输入漂移检查保持原协议。
3. 后续抽取、翻译、深校、缓存 QA、精确 XLSX 写回和本地读回都只基于该归档副本；处理中不写飞书。
4. 本地 `cache-lint`、成品逐格读回和交付目录检查全部通过后，再读取在线 revision；与基线不一致时停止并重新比对，不盲目覆盖。
5. 只写用户指定 sheet、行列范围，分块记录每次写入后的 revision；完成后在线读取源列和目标列，与本地最终缓存逐格比较。
6. “本地成品完成”和“飞书回填读回完成”是两个独立验收点，任一失败都不得声明完整交付。

## 验收门禁

独立评估与对白质量反馈按 `INDEPENDENT_TRANSLATION_QUALITY_EVALUATION.md`：合并同批批准名称基线，记录语义审读覆盖，并对深校引入或加重的问题单独计数。auditor 输入包括主控源文、原译、上下文和术语；仅因输入契约或结构测试通过，不能宣称模型已消除语义错误。

姓名快照使用 `run_approved_name_snapshot.py`，将输出 JSON 作为 pack 和 cache-lint 的同一 `--term-base`。对白语义检查有三个不同证据：无源文的目标盲读、含源文/原译/话轮的审计、源条件化的已知语义回归规则。盲读不是确定性保证；角色仍未知时不得依据交替行号猜测。具体协议、费用影响和语境豁免见独立评估规范。

1. `cache-lint`：空译文、中文残留、占位符/标签/数字丢失、强术语遗漏和未请求语言必须为 0。
   初译后先执行保守的本地残留修复：只替换该行 `term_hits` 中仍残留的中文术语和章节序号；无法确定的中文正文不改，继续由 `cache-lint` 阻断。
2. `apply-dry-run`：普通模式可打开，样式引用合法。
3. 精确写回：文件、sheet、行号和源文四重匹配；源文漂移立即停止。
4. `readback-gate`：所有目标列非空，交付目录无过程文件；`QA摘要.xlsx` 不作为译文表重复扫描。
5. manifest：每阶段记录 `running/done/failed`、耗时和产物路径；API key 不得进入任何产物。
6. 恢复任务：计算阶段用 `resume`，已有合格产物需收口失败状态时才用 `reconcile`；不得手工改 manifest。

## 模型角色与写回边界

- 只有用户明确要求深校时启用 reviewer/auditor；V2 三个模型阶段使用中转 API，不启用 Codex subagent，失败后也不自动切换通道。
- review 模式用于已有译文深校，默认 full；translate 模式未要求深校时使用 basic，sampled 不声称全量。
- 输入是唯一文本、当前译文、术语命中、语境和受保护 token。
- reviewer 输出 `KEEP/FIX` 建议，auditor 独立裁决；通过主控覆盖、语义与结构校验后才精确写回，模型不直接修改 workbook。
- 中断保留已验收 checkpoint，resume 只补未完成格；同一任务目录只保留一个主控写入者。
