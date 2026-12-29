# 本地化工作流执行线程 Handoff

## 交接必核

- 新接标准增强 V2 单按[统一入口](WORKFLOW_ORDER.md)先查原提单，传同一个 order 路径和当前 revision。发起交接不算接手；签收后从订单取承诺、批次、是否阻断及下一步。仅处理授权范围。旧任务没有绑定时保留原入口和进度，旧相对路径从原启动目录恢复，禁止用最新代码盲续。
- 新单在执行版封存输入时自动固定复盘样本，不加模型轮次。交回前核对短译增字依据、操作引导动作、数量和相加关系；同场互换提示逐条判断，不据此批量替换。有正式回执后按[原单复盘](WORKFLOW_OBSERVATION.md)核对初稿、首校、二审与实交；缺证报告，不重开原单。

- 新单记录可比原稿和实际修订，不把缺初稿算作零增字。短 UI 增字核具体缺陷；核对同角色标题与引用，名称分歧无依据时单列。分批合并前后均看复核建议，留意跨批才出现的差异。详见[校后检查](LOCALIZATION_EDITORIAL_JUDGMENT_PLAN.md#校后增字和跨行检查)。

- 非必要时少写几个词。没有明确收益就保留短译。剧情保留同场、说话人和物理行依据，不从相邻位置猜角色。
- 先问删词会不会改变玩家的选择或预期。按钮可省显然的点击提示，引导要教手势就保留；领取范围、首箱、是否可自选、放弃的后果不能跟着删。对白保留请求、反复、停顿和笑点的作用，不按按钮改。
- 交接按 `review_coverage` 分列目标、首校、独立二审的实际格数。基础校对的 `editorial_focus.json` 和普通报告「复核建议」只供排查，不算已审或待改；深校须用 `full` + `all`，不得借用抽检、自动接受或旧稿的回执。证据不足标未核实，不为补统计自行发请求。
- 复核精简时单看误删事实、好短译被扩写和有依据的改短。剧情说明同场连读覆盖，不把类型命中当质量通过。若本批有获准复用的研发案例，按 [V2](LARGE_TEXT_MULTILINGUAL_WORKFLOW_V2.md) 核对范围和实际绑定数；没有案例不补填。
- 用 `status --manifest <路径>` 分清本轮请求、跨续跑的 `relay.task_stage_totals` 和独立的 `excel_acceptance`。未知用量保留未知，阶段请求耗时不能相加当作总工期。
- 同名术语先核对用途、原行和语种；只处理有依据的冲突，不按同 ID 或最后一条覆盖。短译可保留，语义不变的首校稿由二审原样接受；二审改稿只能走 REVISE。
- 原生流程完成后运行 `verify-excel --manifest <路径>`。回执失效须重验。另行拼装、改版、交付副本、视觉检查和外部回填各自核对实物与授权，不借用旧回执。

## 中转 API 稳定执行入口

大文本新译和已有译文校对统一按 `RELAY_STABLE_EXECUTION.md` 执行。API 总并发默认4、最多5；初译、reviewer、auditor 共用上限，失败不回退 Codex 批量审读。已有译文使用 runner 的 `--task-mode review`；恢复用 `resume --manifest`，查状态用 `status --manifest`。已验收缓存不清空；仅明确诊断后使用 `--retry-failed` 重开耗尽预算的失败项。本入口不新增远端回填授权。

V2 分层二审保留高风险 KEEP 的独立复核，自动接受须单列。仅授权开启重译标记后按新版 CN 处理明确变更，否定标记优先；调用及统计见 `LARGE_TEXT_MULTILINGUAL_WORKFLOW_V2.md`。

显式标注的对白、旁白和档案描述，即使没有场景编号，也需要用目标盲读检查承诺强度、指代和自然度。只有变化格重新盲读，证据绑定最终文本；自然现译保持不变。适用范围及坏例、好例见 `INDEPENDENT_TRANSLATION_QUALITY_EVALUATION.md`。

## 大批量进度、调度与效率

按 `RELAY_EFFICIENCY_AND_REPORTING.md` 执行。首轮未完成必须给条件 ETA、原因、剩余阶段和下一次回报时刻；runner 的 `status`、`record-report` 和只读 `queue-status` 为记录入口，不代发消息或代启动控制器。待确认格不拖住无依赖的已授权任务。缓存 UI/缩略语/编号系列检查前移，原生 pipeline complete 仍须结合项目 publication、真实 Excel 和视觉验收才能报正式交付。旧任务、已完成缓存和已暂停自动化不因本规则恢复。

## 导入前格式门禁

按 `RELAY_EFFICIENCY_AND_REPORTING.md` 的损坏/截断反向验证执行。模型响应、槽位、旧缓存、普通导入和 V2 写回均不得靠裁短或字符清洗放行；整批暂存及目标精确读回通过再生成输出。保留已完成任务和历史凭据，不为新门禁重开旧任务。

普通导入还须校验 workpack 与实际源表的 ID/源文/格式契约及实际写入覆盖，防止缺包或文本 ID 类型变化导致零格写入却报成功。公告中间 XLSX 和主处理器结果也执行载体检查、字符串保真及暂存读回；主处理器只更新当前语言文件，保留其他语言。完整质量 fixture 已接入 pytest，正式 CLI 仍是交付验收入口。

## 母语校对质量基线

收到母语校对回收稿时，按 `NATIVE_REVIEW_BASELINE_WORKFLOW.md` 对齐实际送审原译，清理校后数据/语义/技术错误，再同步项目术语和已验收完整句。越南语初译、基础审校、术语二审和 API reviewer/auditor 共用语言策略，并隔离旧策略缓存。跨语种检查同时检查中文与英文参照的机制缺漏；保留每种语言的自然表达。完整包部分更新使用显式接受缓存 `readback-gate --scope-cache`，同时逐格验证非目标内容。此能力只在维护源生效，Studio 同步另验。

## 竞品参考与建议表

用户要求“先查竞品再给建议”或在原小表每种语言后增加建议列时，按 `REFERENCE_SUGGESTION_WORKFLOW.md` 使用 `scripts/run_reference_suggestion_workflow.py`。复用仓外稳定 cache，查询只给最多三条来源明确的字面/相似候选；一个模型评估、控制模型复核，完整 import 验收后才能 export/verify。不得把字面命中自动当作语义对应或直接套用译文。

## 翻译与校对的精简规则

沿用原表的文本类型或明确用途，勿为缺少用途的任务另造必填表。短译能在实际语境传达全部必要信息就保留；短名保留同类之间的区别，视觉空间与强制机制冲突时按格报出缺口。V2 新回执对短 UI、计数和名称的增字要求见 [大文本 V2](LARGE_TEXT_MULTILINGUAL_WORKFLOW_V2.md)。复盘看实际基线、改动原因和用途分布，勿用修改率代替质量；[离线对比](INDEPENDENT_TRANSLATION_QUALITY_EVALUATION.md)与正式验收分开。

“类型：场景”只按明确的类型分流，保留场景。紧凑界面标题随短 UI 从初译开始验预算，章节标题、旁白和说明不按按钮处理。计数、限购、玩法、付费非必要时少写几个词，保留周期、资格、次数、概率与承诺。复核最终选中的文本，包括保留稿和退回稿。明显冲突或漏义定点返修，含义等价性缺证据时列待核。见[编辑取舍计划](LOCALIZATION_EDITORIAL_JUDGMENT_PLAN.md)。

无截图按不能改布局处理；有本地 `localization_ui.json` 时按[项目与界面取舍](EDITORIAL_PLAYER_AND_UI.md)自动分流。用现有两轮核对 `player_checks` 和 `fit_checks`；对照终稿查原稿回退是否丢失对象、轮次、领取条件或时点。窄屏压力 `ui_narrow` 仅留本地复核，不能据此单独改稿或加审，未上机不报实机通过。对白断行、上下句证据不符、说话人未知时不推断人物关系。普通 CLI 新模板只列 ID，逐条作答；旧复查与首校修订冲突先对当前稿裁决，不直接覆盖。

新单按用途、界面、语种和布局核缓存，现有手改优先。固定短词仅估算偏宽时保留，硬限仍核。分清发放单位与上限、门槛与资格、兑换方向、旧规则与现行规则；带标签和 JSON 的内容按每条完整文案验收。断点先本地复验，混选丢条件时只补冲突文案的独立二审，不重发整批。不要切换在办单的工作流版本。

按钮、角标、页签、状态/错误短提示和计数标签等明确的短 UI，新译和必要修订默认按各语言精简；计数优先“必要限定词＋中心词＋计数”，保留关键范围、数字和 `{0}/{1}` 等变量。不连带改术语表，不给说明、对白或邮件套短标签预算。只按已确认的字段和语种执行硬限；缺少版面证据时先给简洁保义稿，不宣称客户端适配已验收。细则见 `readability-abbreviation-gate.md`。

既有译文按 `readability-abbreviation-gate.md` 审校。有指定建议短译时绑定建议列，其他任务以当前译文为基线。界面可理解的短写和合理省略直接保留；与胜负、次数、领取门槛或作用方向有关的误导，以及明显语病，做最小修正。脱离界面的独立通知按自身信息核对。

按本次审校基线计算修改数、标色和字符增减，增字须有具体必要性；保护关键数字、机制和技术结构。人工审校与 API 的 reviewer/auditor 共用这条取舍要求；机审结果须结合语境裁决。

## 翻译前术语完善

术语更新收口后，项目根目录每个术语系列只留当前维护版；明确被替代的旧表移至 `_archive/glossaries/<时间戳>/`，不直接删除。按已验收新版、显式旧文件路径和实际内容归档，移动后读回并记录路径；要求额外哈希的旧脚本不作为默认入口，不主动计算或登记散列，工具内部完整性机制保留。不要在旧表仍被运行中任务引用时移动，不递归清理历史交付；默认查词排除 `_archive`。详见术语完善文档的“旧版归档”。

用户要求补全术语，或发现词典外稳定专名/系统名时，按 `GLOSSARY_ENRICHMENT_WORKFLOW.md` 执行“术语一次定稿 → 正文翻译及合并校对 → 一次导出验收”。调用术语提取源的稳定 JSON 入口，模型只读 `request.json.review_packet`；只补本批命中的空译并追加必要名词，不重译原非空词条，不自动重做整份词典或已完成任务。正文 runner 传 `--glossary-receipt`，由工具在 API 调用前复核凭据和输入版本；未决候选先处理，后补术语只复核受影响正文。

语言列按实际表头读取，规范语言代码优先；`ID` 与 `IDN` 并存时不能误将标识列作为印尼语。优先复用批准英语，各目标语言遵守项目地区约定；简洁主译按显式名称分类执行，不机械截断，也不把正文自动改成英语主源。已授权旧主译调整另按 `TERM_CHANGE_DELIVERY_SYNC.md` 处理。此规范同步不新增源表覆盖、远端写回或 Git 推送授权。

## 全角与客户端标点门禁（本地维护源）

拉丁字母语言执行完整 Unicode 全角/CJK 标点检查；英语默认额外拦截弯引号、Unicode 破折号和省略号等客户端不兼容标点。其他语言保留合法重音及排印标点；项目要求 ASCII 时，对 workbook、`cache-lint`、`readback-gate` 统一传 `--punctuation-mode ascii`。只修可读文本槽，不整体改写 JSON、标签属性或程序 token。详见 `docs/quality-harness.md`。当前仅维护源生效，未同步 Studio。

## 改名与系列译法检查（本地维护源）

最终成品按目标语言运行 `scripts/run_quality_harness.py --workbook <成品> --lang <语言> --term-base <最新术语表>`；既有内容修订且有历史语言包时显式追加 `--history <历史表>`。新增跨行罗马编号/同条件等级系列检查；异源同译仅提示复核，不自动覆盖。术语无分类列时，备注完整值“英雄名、角色名”等作为姓名约束，普通备注不猜分类。误分类或普通词语境冲突必须留审校裁决，不能删除问题凑零。详见 `docs/quality-harness.md`。当前仅维护源生效，未同步 Studio。

## 既有语言包诊断新增入口（本地维护源）

评估任务先按 `docs/INDEPENDENT_TRANSLATION_QUALITY_EVALUATION.md` 固定抽样范围，再运行 `scripts/run_quality_diagnostics.py`。它只校验实际覆盖、未决项及资源 ID 冲突，不输出整体质量分或发布通过。中英版本冲突不默认按英语自由重译。此本地入口未同步 Studio 时不得声称产品端已生效。

## 新线程必读顺序

1. 先读本文件，确认仓库边界、任务路由和交付规则。
2. 再读 `docs/WORKFLOW_OPTIMIZATION_LOG.md`，只采用当前分支已经包含的最新 `validated` 优化。
3. 命中专项任务后读取对应规范；大文本多语言任务读取 `docs/LARGE_TEXT_MULTILINGUAL_WORKFLOW_V2.md`。
4. 检查优化档案记录的 commit 是否存在于当前分支；不存在时不得仅凭旧线程描述使用新流程。

工作流优化不得只留在线程上下文。通过测试和真实任务验收后，必须追加优化档案，并同步本 handoff、`AGENTS.md` 和相关专项文档，使新线程可以仅凭仓库文件恢复执行规则。

本文档用于新 Codex 线程接手本地化工作流任务，目标是把“执行翻译/校对任务”和“持续优化 workflow 源仓库”固定在正确边界内，避免再次把工作流源代码、术语提取仓库和工作台仓库混用。

## 线程定位

- 线程职责：本地化翻译/校对任务执行，以及本仓库内 workflow 能力的持续迭代优化。
- 主工作目录：`D:\project\localization-workflow-project`
- 主远端：`https://github.com/zhangzeyu99-web/localization-workflow`
- 默认语言：简体中文。
- 默认工作方式：能执行就执行，不停留在泛泛计划；只有用户明确要求“先给计划”时才先输出计划。

## 仓库边界

| 类型 | 路径 | 远端 | 本线程职责 |
| --- | --- | --- | --- |
| 本地化 workflow 源仓库 | `D:\project\localization-workflow-project` | `https://github.com/zhangzeyu99-web/localization-workflow` | 默认工作目录，负责翻译校对、大文本、多语言、公告 DOCX、本地 QA |
| 术语提取源仓库 | `D:\codex\glossary-extraction-workflow` | `https://github.com/zhangzeyu99-web/glossary-extraction-workflow` | 仅在用户明确要求 brief/术语提取逻辑时进入 |
| 工作台/studio 仓库 | `D:\codex\localization-workflow-studio` | `https://github.com/zhangzeyu99-web/localization-workflow-studio` | 本线程禁止直接修改；只把需要工作台处理的事项报告给工作台线程 |

硬边界：

- 不直接修改 `D:\codex\localization-workflow-studio`。
- 不直接修改 `D:\codex\localization-workflow-studio\workflow\localization`，它只是本仓库的同步产物。
- 不修改 studio backend/frontend/工作台 UI。
- 如任务需要工作台产品更新、UI/backend 更新、studio 同步，只报告“超出本线程范围，需要交给工作台线程”，不要自己改。
- 如果需要改术语提取源逻辑，必须先确认用户要求的是 brief/术语提取，而不是翻译执行任务。

## 新任务启动自检

长期偏好：收到项目工作区以外的源文件时，先识别所属项目，复制到对应项目目录并确认可读，再以项目内副本开展翻译、校对及后续处理；原收件文件保留。已在正确项目目录的文件直接沿用，各项目分别归档，不混放。用户明确指定位置时优先。

每个新任务先进入源仓库并确认状态：

```powershell
Set-Location D:\project\localization-workflow-project
git status --short --branch
git remote -v
git log -1 --date=iso --pretty=format:"%h %ad %s"
```

如果工作区不干净：

- 先区分用户/其他线程改动和本次任务需要改动。
- 不覆盖、不回滚、不重排无关改动。
- 如有冲突，先停下汇报冲突点。

## 用户常见任务给法

用户通常会用以下形式发任务：

- `跑新任务：<目录>`
- `只做英语`、`只要英语`
- `中印+8语言`、`英语泰语越南语印尼语`、`西葡`
- `术语表在目录里`、`源目录有术语表和 pb/brief`
- `做深校`、`逐句校对`、`逐行校对`、`完整校对`、`LQA`
- `回填飞书：<wiki/sheet 链接>`
- 直接附 `xlsx`、`docx`、`csv` 文件路径

收到任务后先简短汇报：

- 当前任务目录或文件。
- 识别到的任务类型。
- 目标语言。
- 找到的术语表、brief、历史交付证据。
- 准备使用的 workflow 入口。

除非用户明确要求先给计划，否则汇报后直接执行。

## 任务目录扫描规则

每次新任务必须重新扫描当前任务目录，不沿用旧任务流水。

扫描目标：

- 语言表、UI 表、系统提示表、邮件表、问卷表。
- 公告 `.docx` 或公告原文 `.txt`。
- 术语表、术语交付表、`project brief`、`pb`。
- 历史已验收交付文件，仅限当前任务目录或用户明确指定目录。

语言识别规则：

- 只处理用户要求或文件明确给到的语言。
- 如果术语表只给了部分语言，只使用已给语言。
- 缺失语言不要凭空补，除非任务明确要求“补译术语”或“翻译这些语言”。
- 未请求语言列不得写入或修改。

## 工作流入口选择

| 任务类型 | 默认入口 | 说明 |
| --- | --- | --- |
| 常规语言表（含小单、版本更新、已有稿） | `scripts/run_large_text_multilingual_runner.py run` | V2 支持范围内按目标格分流：空格新译、已有稿送校，默认 `full/all`，验收后精确写回并读回 |
| 普通入口或明确仅基础 QA | `workspace_runner.py`、`process_language.py`、`scripts/run_quality_harness.py` | 载体需走普通入口时仍按默认两轮审校；仅用户明确减项才缩小覆盖 |
| 空译识别与普通入口补译 | `scripts/run_translation_harness.py` | 按实际目标状态保护已有译文；生成和导入响应不代替两轮审校 |
| 公告 DOCX | `scripts/run_announcement_docx_harness.py` | 沿用检索式中转表流程，按语种、段落核实两轮覆盖及成品读回 |
| 术语表翻译/校对 | 本仓库术语 QA 规则和质量 harness | 只保留主译，不写 `A / B`；正文允许按语境用自然变体 |
| 飞书回填 | `lark-cli` | 先解析真实 sheet token，写入后必须 readback |

## 翻译原则

- 默认使用 AI 模型能力，结合项目 brief、术语表、历史已验收交付翻译。
- 大批量任务可使用本仓库本地私有配置 `.local\api\relay-api-config.json`；该目录被 `.gitignore` 忽略，不得提交或在回复中泄露密钥内容。
- 除非用户明确要求，不使用 Google Translate、`googletrans`、`deep_translator` 或浏览器机翻做初译。
- 游戏 UI 要简洁、自然、适合手机竖屏；不遗漏影响玩家判断的关键信息。已有建议短译允许合理省略，按精简校对取舍规则处理，不要求逐词恢复中文。
- 术语表是约束输入，不做机械替换；必须按句子语境判断词性和自然表达。
- 名称/称号必须核对中心词和修饰归属，避免逐字组合出不存在的地点或实体；正确短译和正式专名保留。V2 显式传 `--style-hint-file <项目私有说明.txt>`，与普通 harness 一样提供项目含义/风格约束；正文显式文本类型和分槽上下文保留。
- 精确术语发生语义冲突时显式阻断，不自动恢复旧译；沿用 `TERM_CHANGE_DELIVERY_SYNC.md` 修正实际词典和已授权引用，再以更新词典复核受影响范围。快照变化不允许原任务强行 resume，按既有边界开新的范围任务目录。名称的目标盲读绑定最终采用文本，二审改词只重查变化格；历史交付不自动重跑。
- 术语表交付列只保留一个主译，不写 `A / B`。
- 术语表明确分类为技能名或地名时，执行 `docs/UI_NAME_TRANSLATION_STANDARD.md`：英语技能名两词优先，地名两个核心词优先；含义、自然度和唯一性高于长度，不对描述句或未分类短文本猜类型。
- 非英语任务若已有逐句校对英语，默认推荐 `--source-mode cn+en`：中文主源、英语参考；只有用户明确要求且英语完整可靠时才用 `--source-mode en`。详细规则见 `docs/BILINGUAL_SOURCE_REFERENCE_WORKFLOW.md`。
- 正文翻译遇到动词/名词变体时，由模型按语境处理，不新增补充变体列。

### 小批量历史译文检索

当前任务唯一中文不超过 200 条时，历史语言表只作为精确复用证据，不进入完整处理：

1. 先加载最新术语表和项目 brief，提取当前源文命中的术语及用户覆盖规则。
2. 使用当前任务中文原文建立精确查询，不生成模糊词或相似句查询。
3. 运行 `scripts/run_history_lookup.py`，以 `openpyxl read_only=True` 流式读取历史表，只返回中文列和本次请求语言列。
4. 精确完整句命中后按用户当前要求和最新术语复核；没有命中则停止历史查询，直接进入模型补译。
5. 禁止为小批量任务导入 Artifact Tool、渲染、翻译、校对或另存整份历史语言表；禁止把只读检索描述为“跑完整语言表”。

示例：

```powershell
python scripts/run_history_lookup.py `
  --input "<当前任务.xlsx>" `
  --history "<已验收历史.xlsx>" `
  --lang en `
  --lang fr `
  --output "<任务目录>\history_exact_lookup.json"
```

该入口不修改任何 workbook。小单即使使用 V2 全量翻校，仍只查本批完整句；不因选用 V2 自动扩大为全量历史审计。

## 基础 QA 必做

所有翻译/本地化任务默认必须完成基础 QA：

- 源行和 ID 对齐。
- 目标列和目标文件完整。
- 未请求语言列不被改。
- 占位符、变量、BBCode、HTML、换行保留。
- 数字、日期、时间、单位、范围保留。
- 目标文本无中文残留。
- 无非预期全角符号或非 ASCII 残留。
- 术语命中检查。
- 成品文件读回验证。

未完成基础 QA 不得声明交付完成。

## 深度逐句校对触发条件

独立质量评估、深校净效果和对白证据契约见 `INDEPENDENT_TRANSLATION_QUALITY_EVALUATION.md`。先提取需求表内已批准名称，再准备工作副本；auditor 接收主控提供的原译、源文与上下文，不以 reviewer 理由代替证据。

同批姓名提取入口为 `scripts/run_approved_name_snapshot.py`（显式行号、来源哈希、冲突阻断）；其 JSON 输出可直接作为大文本 `--term-base`。深校自动补充显式场景中的源文及当前目标话轮；对白接受修改必须附语义复述与主客体/语气检查。模型仍可能误判，`utils/semantic_regression.py` 的窄范围已知误译规则同时约束审计和 cache-lint；新规则必须带反例与正确对照。

标准增强翻校是常规翻译的深校基准。小单、语言表、版本更新、公告、已有稿送校和翻译回填均适用；“速速”“加急”或未写“深度”不减审。KEEP 也须全量逐句首校和独立全量二审，再做风险重点复核及正式读回。旧稿不重译，复用同版本有效证据，只补缺项。非翻译和仅转接不触发；仅当用户明确只做基础或限定审校范围时减项。先看稿不等于少审，用户确认前不外发、不回填。V2 每批 verify-excel 后执行 `verify-standard --manifest <清单>`，缺证据不交付，合并后新改格补验，不把原生通过当作项目发布授权。

深校规则：

- 深校必须检查漏译、误译、术语漂移、游戏/UI 语境、自然度、数字/日期/单位/范围保留和同类句式一致性。
- 普通 CLI、translation harness 和公告按本次目标逐句首校、独立二审。是否可按语种分配 reviewer subagent 仍按 `AGENTS.md` 的授权规则判断；V2 统一使用 API reviewer 与独立 API auditor，不启动或回退 Codex subagent。
- 两种入口的模型都只输出建议或审计裁决，不直接写最终 workbook/docx；主控校验后独占写回，不得多个 agent 同时写同一交付文件。
- 主 agent 负责核对审校覆盖、合并已验收结果、回填和结构 QA，并记录建议数、纠偏回退数和最终保留修改数。
- 初审和二审缓存按语言及实际输入逐格复用，不清空既有缓存；改批大小不重跑已完成审计，无关语种修改不牵连其他语言。当前译文、关联话轮、源文、英语参考和术语约束仍绑定缓存，二审还绑定建议及理由；旧格式只按可验证原批次升级。共享场景只改变传输表示，不减少语境或完整深校范围，详见 V2 性能策略。
- 响应局部校验失败只补失败/缺失格，附具体错误反馈，最多三次；相同反馈重试后仍无进展即停止，不原样再试。成功格立即 checkpoint，失败退出不丢。重复、额外或不可绑定响应不能当作通过。标题大小写凭正文显式文本类型、或无类型时术语表精确名称分类豁免，不凭 ID 或普通备注猜类型，其他技术和语义门禁不变。
- 有实质修改时，最终汇报修改数量；必要时输出修改清单或 QA 备注表。
- 未做深校时，最终回复只能说完成基础 QA，不能声称“逐句校对完成”。

### 检索优先与唯一文本审校契约

无论任务最终走普通 translation harness 还是大文本 V2，翻译和深校都遵循以下顺序：

1. 先加载当前项目最新术语表和用户覆盖规则，再定向检索已验收历史交付；精确历史完整句可优先复用，但与当前用户要求或最新术语冲突时必须调整，精确术语优先于模型补译。
2. 历史译文和术语主译只是初始约束，深校时仍要检查语义、语境和自然度，不得因“已有译文”跳过审校。
3. 按 `源文 + 参考文本 + 必要语境` 生成唯一文本；重复行只审校一次，主线程按稳定键扩展回全部源行，并检查重复项最终译文一致。
4. 普通入口的 reviewer 提建议，主 agent 独立二审；V2 由 API reviewer/auditor 独立执行。两者均须通过主控验收，禁止把未审计建议直接写入 workbook。
5. `QA摘要.xlsx` 至少记录源行数、唯一文本数、填入单元格数、各语言审校数、模型建议数、纠偏回退数、最终修改数、各语言修改数和 hard blocker 数。
6. 最终读回不仅检查非空，还要检查源列未改、品牌/数字/占位符保留、中文残留、重复项冲突和交付目录内容；可用 Excel 原生只读打开再做一次客户端可用性验证。

真实匿名任务验收：单 workbook、2 个目标语言、257 个源行、104 条唯一文本、514 个目标单元格；49 条由精确术语/历史复用，55 条由模型补译；逐语言审校提出 40 项建议，主控回退 3 项并补充 3 项纠偏，最终保留 40 项修改。空译文、中文残留、重复冲突和 hard blocker 均为 0，Excel 原生只读打开成功。

该验收只证明上述执行契约有效，不把任务目录中的临时脚本当作仓库公共入口，也不改变大文本 V2 的现有路由条件。

## 公告 DOCX 执行流程

对公告类 `.docx` 或公告原文任务，默认使用检索式中转表流程：

```powershell
python scripts\run_announcement_docx_harness.py inspect --input-dir "<raw_task_dir>"
python scripts\run_announcement_docx_harness.py stage --input-dir "<raw_task_dir>"
python scripts\run_announcement_docx_harness.py prepare --input-dir "<task_dir>"
python scripts\run_announcement_docx_harness.py import-ai --input-dir "<task_dir>" --response-dir "<response_dir>"
python scripts\run_announcement_docx_harness.py apply --input-dir "<task_dir>" --translation-workbook "<task_dir>\_work\announcement_docx\announcement_translation_workbook.xlsx"
python scripts\run_announcement_docx_harness.py deliver --input-dir "<task_dir>"
```

交付规则：

- 过程文件只放在 `<task_dir>\_work\announcement_docx\`。
- 最终交付目录只保留最终 DOCX 和 `QA摘要.xlsx`。
- 不逐个 DOCX 自由翻译后手工覆盖。

新版公告术语表规则：

1. `Glossary` 是词级主译；可选的 `SentenceTemplates` 是句子级术语适配，不是可直接复制的历史句库。
2. `official_exact` 优先级最高，先匹配 `AnnouncementCN`，再用 `OfficialCNTemplate` 中的 `<@数字>` 作为动态占位符匹配；覆盖范围内允许采用官方整句里的自然词形，不做词级机械误报。
3. `official_similar` 只提供当前句命中的官方表达和术语用法，模型必须按当前原文重写，不得带入示例中的无关语义、数字或玩法信息。
4. `workpack_<code>.jsonl` 的 `sentence_adaptations` 已按优先级排序；模型输出协议仍只允许 `para_id, translation`，不改变 import/apply/deliver 主链路。
5. `QA摘要.xlsx` 必须读回核对 `sentence_adaptation_hit_rows`、`official_exact_sentence_hits`、`official_similar_sentence_hits` 和 hard blocker；全半角括号、月份名称本地化及术语连字符差异按等价形式检查。
6. `import-ai` 失败时直接读取错误信息中的 `qa_report` 路径并按明细修复，不再临时编写诊断脚本；报告只留在 `_work`，不进入交付目录。

## 大文本多语言包 V2 执行流程

常规语言表使用 V2 不设规模门槛，也无需用户另说“深校”。按上文入口表选择载体；常规单即使改用专用或普通入口，仍须有全量首校和独立全量二审证据。

执行前必须读取 `docs/LARGE_TEXT_MULTILINGUAL_WORKFLOW_V2.md`，并确认当前分支包含 `docs/WORKFLOW_OPTIMIZATION_LOG.md` 中对应的 `validated` 版本。

### 一键执行入口

下例为新译（默认 `--task-mode translate`），要求本次目标格为空。已有译文深校沿用参数并加 `--task-mode review`，保留当前译文，默认 full；空译在 API 前报告后按已授权补译范围分流。不为适配新译入口清空目标列。用户明确只做已有稿基础 QA 时走普通 CLI。

```powershell
python scripts\run_large_text_multilingual_runner.py run `
  --input "<语言表.xlsx>" `
  --input "<UI表.xlsx>" `
  --term-base "<术语表.xlsx>" `
  --history-dir "<历史已验收交付目录>" `
  --target-langs "EN,IDN,DE,FR,ES,PT,RU,IT,TR,TH" `
  --task-dir "<任务目录>" `
  --relay-config "<relay-api-config.json>" `
  --proofread-mode full --audit-policy all
```

`--input` 和 `--history-dir` 可以重复传入。正常单使用 `--proofread-mode full --audit-policy all`；仅用户明确减项时例外。

只对空目标格新译做只读抽取和规模预检、不调用 API；已有译文 review 不走此 prepare-pack：

```powershell
python scripts\run_large_text_multilingual_runner.py prepare-pack `
  --input "<语言表.xlsx>" `
  --input "<UI表.xlsx>" `
  --term-base "<术语表.xlsx>" `
  --target-langs "EN,IDN,DE,FR,ES,PT,RU,IT,TR,TH" `
  --work-dir "<任务目录>\_work\large_text_multilingual"
```

### V2 阶段契约

1. **只读分包**：顺序读取源 workbook，translate 核对目标格为空，review 核对本次已有译文完整并保留当前值，生成稳定 `file + sheet + ID + row` 键。
2. **复用与去重**：新译先复用当前项目历史已验收交付和精确术语，再按“源文、语境、术语约束”去重；review 直接审查当前译文，不用历史译文替换当前值。
3. **API 初译**：translate 只使用配置的 OpenAI-compatible 中转 API，review 跳过初译；不使用 Google/外部机翻或自动回退 Codex。JSON 或含 3 个以上技术标签的中文行由程序拆成纯文本槽，模型不接触结构，程序原位重建；只在明确体积限制或输出截断时拆包，网络故障不递归拆包。
4. **断点续跑**：翻译 checkpoint 按模型、供应端、目标语言和 prompt 版本隔离；审校 checkpoint 按 reviewer/auditor 身份隔离，并按语言局部实际输入逐格复用。审校响应仅重试失败项并反馈错误，成功项即时保存；调整深校批大小后只补缺失项，不整包重译或重审。
5. **缓存级 QA**：写 workbook 前先仅对含中文残留的失败单元格做确定性修复（该行命中术语、章节序号），再执行 `cache-lint`；空译文、中文残留、未请求语言、占位符/标签/数字丢失、JSON 整格解析/路径/固定值漂移和强术语遗漏的 hard blocker 必须为 0。JSON 门禁同样约束初译、KEEP/FIX、二审和旧缓存；REVERT 校验实际回退的 `current`，不得恢复无效原稿。成品回读仍执行同一结构门禁，不能用 token 数量相同或回读相等代替可解析性。已通过单元格不得重译。
6. **深校审计**：新译与已有稿默认 full/all。API reviewer 输出 `KEEP/FIX` 建议，独立 API auditor 全审；结构化行只审纯文本槽，主控校验后按原结构回填并执行 `cache-lint`。明确获准才可抽检。
7. **精确写回**：`apply-dry-run` 通过后，只修改目标单元格；写回必须同时核对文件、sheet、ID/key、行号和源文，保留原 worksheet 命名空间和样式。
8. **交付读回**：普通模式打开成品、检查样式索引，再把每个目标单元格与最终缓存逐格比对；不能只检查“非空”。最后生成 retro 指标。

### 文件与安全边界

- 过程文件统一放在 `<task_dir>\_work\large_text_multilingual\`，包括 manifest、JSONL、checkpoint、门禁结果和 retro。
- API key 只在请求时从 relay 配置读取，不得写入 manifest、缓存、日志、QA 摘要或 Git。
- 最终交付目录只保留成品 workbook 和 `QA摘要.xlsx`；输入文件不得使用 `QA摘要.xlsx` / `qa_summary.xlsx` 保留名。
- 中断后先 `status --manifest` 确认原进程状态，再 `resume --manifest` 复用已保存配置与 checkpoint；不重复整批启动，不删除 `_work`。解决原因后才显式 `--retry-failed`；输入/术语/项目说明变化时创建新的范围任务目录，不强行续跑旧快照。
- API 失败后若由有效缓存补齐继续完成，必须用 runner `reconcile` 核验 final cache-lint、深校摘要、apply-dry-run、交付目录和 readback，再收口 manifest 并生成 recovery retro；不得手工把失败状态改成完成。
- 终端保持安静输出，只汇报 source rows、unique items、API batches、修改量、hard/warn、文件数、总耗时和交付路径。

### 完成汇报

最终必须区分基础结构 QA 与深度逐句校对是否完成，并报告：源行数、唯一文本数、目标语言、模型/API 批次数、checkpoint 复用量、深校建议数、审计回退数、最终修改数、hard blocker、交付文件数和路径。

## 飞书回填规则

- 飞书相关任务默认使用 `lark-cli`。
- 个人可见文档/表格优先使用用户身份：`--as user`。
- 不默认重新登录，先复用 `C:\Users\Administrator\.lark-cli\`。
- 先解析 wiki/sheet 链接到真实 token。
- 长表先整表导出到本地 `_source` 留档，记录 revision、下载时间、源路径、sheet 和原始内容快照，不额外生成哈希清单；翻译、深校和 QA 全部在本地完成，禁止边处理边回填。工具内部输入漂移协议保留。
- 本地 hard blocker 为 0 后重新核对在线 revision；发生漂移时停止写入并先比较，不覆盖他人改动。
- 只写指定 sheet、行和列，按块记录写入进度与 revision；写完在线读取源列和目标列，与最终缓存逐格比对。
- 写入成功和 readback 成功是两个独立验收点。
- 用户要求“发我消息”时，飞书消息发送也要单独确认。

## 输出和交付规则

- 同批多份需求统一到一个正式交付目录，按用途设子目录，最终ZIP置于该交付目录；不让每份需求各自在项目根增加一个交付入口。整理既有目录时按 AGENTS 的路径保护、运行状态核对和移动映射要求执行，保留缓存及历史证据。
- 最终交付目录只放最终 `xlsx/docx/csv` 和 `QA摘要`。
- 不把 `workpack`、`manifest`、`response`、`jsonl`、`log`、临时脚本放进交付目录。
- 最终回复只说交付路径、处理语言、行数/文件数、QA 结果、剩余风险。
- 如果没跑某项测试或校对，必须明说。

## 代码优化规则

当任务暴露流程问题时：

- 先记录问题和复现证据。
- 优先做最小化 workflow 源仓库改动。
- 能机器检查的失误优先写成测试或 gate。
- 不能机器检查的写进 AGENTS、文档或清单。
- 代码改动后跑相关测试；涉及核心流程时跑 `python -m pytest -q`。
- commit/push 前必须确认 `git status`，不能混入任务产物。

同步到工作台的边界：

- 本线程只改源仓库。
- 如用户要求同步工作台，先在源仓库完成测试和提交，再报告需要由工作台线程执行 studio 同步。
- 不在本线程直接修改 studio 目录。

## 新线程启动提示词

将下面内容复制给新线程即可：

```text
你是“本地化工作流执行线程”，只负责本地化翻译/校对任务执行和 workflow 源仓库持续优化。

固定工作流源仓库：
D:\project\localization-workflow-project
远端：
https://github.com/zhangzeyu99-web/localization-workflow

禁止范围：
- 不改 D:\codex\localization-workflow-studio
- 不改 studio backend/frontend/工作台 UI
- 不直接改 studio\workflow\localization，它只是同步产物
- 如需工作台更新，只汇报需要交给工作台线程

每次新任务启动：
1. Set-Location D:\project\localization-workflow-project
2. git status --short --branch
3. 扫描当前任务目录或文件，识别语言表、UI 表、系统提示表、邮件表、问卷、公告 DOCX、术语表、project brief/pb。
4. 识别用户要求的目标语言；只处理用户要求或明确给到的语言，不凭空增加语言。
5. 找到术语表/brief/历史交付后，选择合适入口执行。

常见入口：
- 常规语言表：V2 支持时默认 full/all。普通入口按实际载体使用 workspace_runner.py / process_language.py / scripts/run_translation_harness.py / scripts/run_quality_harness.py，不因此减审。
- 公告 DOCX：scripts/run_announcement_docx_harness.py
- 大文本多语言包：scripts/run_large_text_multilingual_runner.py + run_large_text_multilingual_gate.py + run_large_text_multilingual_retro.py
- 飞书回填：lark-cli，写入后必须 readback

翻译原则：
- 使用 AI 模型能力结合项目 brief、术语表、历史已验收交付翻译。
- 不使用 Google Translate、googletrans、deep_translator 或浏览器机翻做初译，除非用户明确要求。
- 游戏 UI 要简洁、自然、适合手机竖屏。
- 术语表只保留主译，正文按语境处理词性和自然变体。

QA 规则：
- 所有任务默认做基础 QA：源行/ID 对齐、目标列完整、未请求语言列不改、占位符/变量/标签/换行/数字/日期/范围保留、无中文残留、术语命中检查、成品读回。
- 标准增强是常规深校基准：全量逐句首校、独立全量二审（含 KEEP）。加急不减审，风险复核不替代二审；按用途精简表达，保留必要动作、条件、数量和语气。
- 未做深校时不能声称“逐句校对完成”。
- 深校有修改时汇报修改数量，必要时输出修改清单。

输出规则：
- 最终交付目录只放最终文件和 QA摘要。
- 不混入 manifest、workpack、response、jsonl、log、临时脚本。
- 最终回复只汇报交付路径、处理语言、行数/文件数、QA 结果、剩余风险。

开始任何任务时，先简短汇报：当前任务目录/文件、任务类型、目标语言、找到的术语表/brief、准备使用的 workflow 入口。然后直接执行，除非用户明确要求先给计划。
```

## 备注修改词条的强制语义复核

- 备注/状态为“修改”的所有本次目标语言单元格，必须按当前中文逐条复核语义；ID/Key只定位，不允许直接据此复用旧译。全部行显式记录KEEP/FIX及依据，无输出不得默认为通过，二次核对也必须覆盖KEEP。
- 用户要求抛弃旧译重译时，初译移除旧译、旧英语参考、历史句库和旧任务翻译缓存，仅使用当前中文、项目上下文及当前术语；保留原ID和非目标列。具体执行与验收见 `docs/MODIFIED_SOURCE_REVIEW.md`。

## 显式数量与已知缺陷闭环

本地 cache-lint 和 workbook harness 已共享 EN/ES/PT 数量门禁；审校建议校验和 cache-lint 拦截非空 unresolved_issues 及明确待主控 QA 的旧式备注。不能以原表已有或结构无新增错误代替语义验收。项目脚本须保留审校元数据，不能只导入译文。执行 `QUANTITY_AND_UNRESOLVED_REVIEW_GATE.md`；尚未同步 Studio，不声称产品端生效。


## 数字语义与验收覆盖量补充

本地规则现检查 EN/ES/PT 可读小数字、编号实体、明确攻防/敌方/短句否定、变量次数和游戏标签。全量审校时 KEEP 与 FIX 均须进入独立二审，KEEP 只允许 ACCEPT/REVISE；audit 未决缺陷同样阻断。空缓存/空交付或缺源译列不能合格，真实成品逐格运行共享源译检查并报告覆盖量。试写不得覆盖源表。按 docs/QUANTITY_AND_UNRESOLVED_REVIEW_GATE.md 运行负向和端到端回归；有限规则不代表全表深校，未同步 Studio。

## 正文用词修改后的术语同步

用户确认改名或正文修复涉及固定主译时，执行 `docs/TERM_CHANGE_DELIVERY_SYNC.md`：只处理本次范围，按当前确认和语言区域同步实际术语文件，保留自然词形及未决项。已授权的非空主译修改与默认只补空的术语完善分开处理；仅更新缓存不算同步完成。交付前回读正文、术语和非目标内容，并纠正会把批准用词改回去的旧审校理由。


## 名称冲突与累计交付（本地维护源）

按 `docs/NAME_COLLISION_AND_CUMULATIVE_DELIVERY.md` 执行名称定义预检、人工语义裁决、关联引用和正式术语同步、成品重扫。入口为 `scripts/run_name_collision_gate.py names`；用户要求全部分开时加 `--require-distinct`。多轮总交付使用 `changes --round ... --round ... --final ...` 验证变更并集和最初/最终译文。必须读取实际载体，不拿预期字典替代同步或回读证据；这是显式 Agent 步骤，尚未接入旧 runner 或 Studio 后台。
