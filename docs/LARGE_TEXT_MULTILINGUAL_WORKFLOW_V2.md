# 大文本多语言工作流 V2

## 审校、计量与实物验收

标准增强翻校是常规翻译的深校基准。`run` 和 `prepare` 默认 `--proofread-mode full`，审计默认 `--audit-policy all`。小单、版本更新、补译、已有稿送校及翻译回填均适用；催快或未写“深度”不减审。保留用户定稿，不清空重译；已有同版回执复用，旧任务沿原参数续跑。用户明确限定基础 QA 或抽检时按限定范围执行，单列实际覆盖，不标全量。

正常单在 `verify-excel --manifest <清单>` 后逐批执行 `verify-standard --manifest <清单>`，非零退出即停止交付。按物理目标格核对两轮覆盖，同时核对去重后逐项首校与独立二审批次（含 KEEP、分段及未决项）、最终缓存绑定和原生 Excel 回执。复用旧回执也要能验证。优先安排高风险二审批次，不缩小覆盖。跨批按 `editorial_focus.json` 核实角色及机制；候选合并后若增改目标，改动格须补齐对应证据。该检查不代替原项目交付门禁、正式件全格读回、实机及授权。

- 校后验收保留真实初稿。新提交的短控件、角标、计数、紧凑标题或短名增字，须用 `meaning:`、`grammar:`、`term:`、`format:` 之一说明具体缺陷，不能仅为统一风格。`stage-order --edits` 沿用原逐格 reason 字段；用原表和原生批次用途核对新增改动，已应用的改动不重判。检查合并目录的 `assembly.json` 中的 `short_expansions` 和 `editorial_focus.json`，核实跨批次的角色名称，勿将复核提示当成定名。详见[增字与跨行检查](LOCALIZATION_EDITORIAL_JUDGMENT_PLAN.md#校后增字和跨行检查)。

- 仅当用户明确只做基础校对时，不额外安排 API 首校或独立二审。原生初检生成 `editorial_focus.json`，普通校对报告另列「复核建议」。按原位置复核机制、目标与条件、对白回应、标题、同名区别和短文本长度，低风险行每十条建议看一条。建议不等于错误、实际抽检或改译许可；用途缺失只沿用短文本软提醒，不猜按钮宽度。实际有证据才改，保留合适短译。
- 只有获准抽检才选择 `sampled`。按唯一审校输入覆盖全部风险项、普通项按稳定签名取 10% 向上取整；选中的全部独立二审，不再二次抽样。明显以剧情为主的任务，抽检不一定省时。深校用 `full` + `all`。实际审校覆盖按原行和语种计算，复用的相同输入映回原格，结构化文本所有槽审完才算一格；请求、槽位、建议行数不能充当覆盖数。旧任务缺证据只报未核实，不能靠重跑补账。
- 对带有场景号及正负邻句标记的对白，还需同文件、同页、同场、行号和业务序号连续、两端引文逐字互证，才附相邻译稿。缺口两侧不连接；不把上下文片段当完整场景，不猜说话人。对照时间、称谓、请求语气和人名；俄语姓名标签保持定名，句中正常变格不因字面不同就替换。
- 翻校取舍看玩家读完会怎么做。按钮已说明点击，可把 `Tap to claim all` 缩成 `Claim all`，不能缩成 `Claim`。若手势本身是教程内容就保留。首箱不等于每箱，必得之一不等于自选，放弃会失去机会的说明不能只剩“放弃？”。审校中的 `editorial_check` 引导比较，不强改短译，不把语境不明的疑问直接改成指令，也不向盲读泄露原文。

- 先识别文本类型；没有时可从主表已有的 `用途/文案用途/usage/copy_role` 读取已知用途，不能据此触发重译。单一周期计数可按源文识别，未知用途不猜屏幕尺寸。中转翻译、首校、独立二审在传输副本中按需附带 `copy_role` 和对应要求，目标语盲读不加源文提示。
- 兼容已知类型后接半角或全角冒号、竖线的场景说明；例如 `dialogue: scene 8` 在请求中拆成 `text_type` 与 `type_detail`，原始绑定保留。正文对白、旁白走叙事校对；简介、章节标题、提到对白的按钮不据场景词误分。显式场景以同文件同页为界。
- 紧凑 UI 和明确的界面标题在初译前按语种传 `ui_length`，有稿时再量可见字符；首校 KEEP、二审 ACCEPT、REVERT、REVISE 均核最终选文。保留软提示和既有豁免，模板分槽还原整格再验。短译不随意改长，不能靠截字或插换行过关。章节标题、剧情、玩法说明不套按钮预算。
- [按玩家理解和未知界面适配](EDITORIAL_PLAYER_AND_UI.md)：可选本地布局设置随新单准备绑定到行及语种；首校、二审比较现稿与候选，角色盲读不传答案。初稿和选文风险分别见 `editorial_focus.json` 和 `final_editorial_focus.json`，都不是审校凭证。旧式自动回退不能自动通过 `verify-standard`，缺证只补问题格。
- 旧验收记录先在本地按实际选文逐条复核机制。结构化文案按同一文本叶核固定前后缀和可编辑片段，不跨 JSON 条目抵消条件。原稿与首校都保留账号或周期、二审局部选回使之丢失时阻断。按断点续审时只重新裁决冲突叶，最多两种补充语境；仍冲突则保留阻断，不反复重发、不将回退冒充通过。
- 计数、限购、玩法、付费非必要时少写几个词。中文主源命中明确句式才附 `gameplay_facts`；区分限购周期错误与缺失、参与与获胜、必得与概率、单选与全得、兑换方向、失去机会与扣除物品。“新卡”不足以证明“未拥有”时列 `semantic_card_eligibility_unverified`，核实或保留限定，不自动替换。未覆盖的语言、复杂条件及多义缩写仍需逐句审校，规则没命中不代表合格。
- 场景说明不触发重译；类型中明确的“不重译”优先。对白二审的盲读依据须对应最终选文。额外命中的对白可能增加审校量。
- 首校建议和二审最终选择分别与当前译文比。角标、控件、计数、紧凑界面标题或名称变长，新增回执的 reason 用 `meaning:`、`grammar:`、`term:` 或 `format:` 开头并说明所修缺陷，例如 `meaning: restored the season reset period`。纯风格扩写不采纳；即使 ACCEPT 了较长的建议也须说明必要性。校验未通过只反馈对应格；不因理由格式更新重跑已验缓存。前缀不是语义正确的证明。独立二审写入断点前按当前源模式复核语义约束。
- `deep_proofread/proofread_apply_summary.json` 的 `copy_decisions_by_role` 按实际汇总单元统计 unchanged、shortened、expanded、revised（等长改动）。可见文本长度不是像素宽度；不能将此汇总当作物理行覆盖、真实屏幕验收或二审调用量。
- 结构保护在首校和二审选文落盘前检查；还原整格后不一致则停止，不静默换回未审原稿。旧回执的 `protected_reverts` 非空、缺审校模式或策略不得认定为已核实。恢复须核对最终缓存、审校范围、目标语、交付目录和读回证据；若缓存晚于校对、检查或读回，先核验变化。已有稿模式按实际入审范围核对目标格，跳过的空源行仍按非目标内容逐格比对。
- 明确用途可区分同名不同义的精确术语；未分清的冲突语种按 `term_scope_ambiguous` 阻断，不套历史译文。一个语种缺值不丢掉其它语种的有效证据。
- 普通全量审校按已完成批次接续独立二审，共享并发和预算；结构化文本保留完整语境，分层抽检仍按完整分组决策。ACCEPT 可省略 final，若回传必须逐字相等；REVERT 取原译，改字用 REVISE。旧缓存逐格复核，异常格不沿用。
- `status` 的 relay 顶层是本轮；`task_stage_totals` 按本任务请求日志累计。request_seconds 为各次请求耗时之和，slot_wait_seconds 为已记录的请求槽等待之和（旧日志未记录等待）；并发重叠不等于墙钟耗时。usage 仅统计返回值，usage_unknown_or_pending 含无回执、失败或未结束请求，均不折算实际账单。
- 原生流程完成后执行 `verify-excel --manifest <路径>`，比对源、非目标、缓存和目标，用 Microsoft Excel 普通只读模式核对成品和 QA 的值及公式。在任务目录写 native_excel_acceptance.json。status 按路径、大小及修改时间检查版本，stale 或 not_verified 须重验；正式交付另需实际排版、项目门禁和对最终文件的确认。
- 离线审校对比：`py -3 -X utf8 scripts/run_quality_harness.py fixtures/quality_regression.json --review-predictions replies.json`。仅给待评模型看 product_contract_cases 的 name、cn、lang、target 等输入，不含 expected。回执为 JSON 数组，每条含 name、status（KEEP 或 FIX），FIX 补 suggested。单列漏判、改长好译、其它误改、仍触发门禁、覆盖异常。通过不等于已证明自然度、费用或实际速度。

### 分批补空与交付复核

- `workbook_headers` 在大小写归一前区分业务 ID 与语种区的印尼语 `id`。双大写 ID 需查证左侧连续序号、右侧独立技术键；旧东南亚表另按 TH/VI 及译文特征判断。证据冲突或目标列重复时停在本地，不能用列序猜写。表头映射不改原表。
- 首校、二审的紧凑文案随传输副本附 `ui_length`，按语种区分可见字符预算、现长、二审建议长度及软硬策略。改变译文时硬超限反馈对应格，软提示不阻断；不把片段当整格，独立盲读不带源文预算。正式校验只在完整术语的目标译名确实命中时排除其内部人名，另一次独立提及仍校验。
- 原生批次通过 `verify-excel` 后，同一中文源单页、各批互不重叠且只补空时，用现有 runner 的 `stage-order --input <原件> --manifest <批次一> --manifest <批次二> --target-langs EN,IDN --term-base <术语> --work-dir <_work内新目录> [--edits <定稿改动.json>]`。不调用中转；按页名、业务 ID、中文及语言回到原行。定稿 JSON 的 `changes` 为对象数组，逐格包含 `id,cn,lang,before,after,reason`；可选 `output` 仅为 xlsx 文件名。旧五列数组须同时有完整 `expected` 矩阵。已落地改动不再覆盖；无效回执、改前值不符、漏格或写入非空格均停止。
- 无原生回执的旧批次仅在 `stage-order` 中现场读回。已出回执却过期、缺文件或配置不一致时须先复核，不能退回无回执路径。`measure --publication` 只读已有证据，缺回执或明确未放行时拒绝计为整单完成。
- 仅生成 `candidate` 和工作证据。缓存检查、目标/非目标校验及 Excel 普通模式读回不代替正式质量检查、人工裁决、排版、QA 和最终文件验收。混合主源、多工作表或同格多版本仍走原项目交付路径。质量回归集按默认语言运行，非英语成品另用 `--workbook` 和 `--lang` 扫描，避免把英语回归题当作其他语种。
- 计量忽略空的 `reset_exhausted`，空发送记录仍报异常。原生与成品有差异时，仅对可验证的单表验收记录按旧有 `source_binding`、`matrix.json`、保留英语数及实物读回重建；保护格与已落地修改不算额外翻译请求。统计不授予交付权限。

### 上下文、术语和结构复核

- 对白只补相同明确场景中紧邻的上下句，结合说话人与对象；按钮看界面和功能，名称还看系列。列名冲突、公式和无关列不作为提示。已有译文与主源有冲突时，先核对这一行的实际字段用途；相邻显示名不可替代配置字段。
- 可选 `--lqa-evidence <本地回执> --lqa-scope 项目@版本@地区语言`。使用视频审计导出的 `lqa-context-v1`，只让同版、同页、同业务键、同屏幕、同用途且原译未变的翻译问题复测通过稿成为提示。无关记录、布局和组装问题不作为改译依据。绑定歧义或内容改变须重核。复测稿必须通过当前源文的技术与语义检查，英文主源或双源绑定 `reference_en`；不得用观察项覆盖语种、版本或工作簿。视频证据不授权回写。
- 同场对白只取能可靠定位的相邻话轮，盲读只看目标语和说话人关系，不给原文答案。邻句是参考稿。带 `target_neighbors` 的二审需结合盲读说明回应、铺垫、语气等是否保留（`interaction_preserved` 和 `interaction_reason`），选回原稿也核对。无可靠相邻话轮不强配；不新增全量审校轮次。复查 `proofread_apply_summary.json` 的 `dialogue_effect_cells` 时，区分连读数量与实际修订数。
- 仅同一工作簿、页、场景内，物理行连续且唯一的明确对白可带入相邻译文。兼容已知 `dialogue: spoken game line in scene <id>, ...` 头，不从场景描述猜用途或补说话人。判断基于当前草稿，相邻行后来有实改时核对最终对话。
- 评估术语变更：`py -3 -X utf8 scripts/run_large_text_multilingual_runner.py term-impact --manifest <任务清单> --term-base <候选术语表>`。按原行语境、目标语言比对概念、分类、允许变体和强制性，输出受影响的原表位置及变更前后命中。结果只供复核，不代表已授权替换或统一异义词。
- 成对检查及正式质量检查会拦截可明确识别的英越语装备“阶级、品质、件数”三个匿名 `%s` 将件数前置，以及颜色标签内外紧邻重复的同一比例。分段任务要检查组装后的整格；相同数值属于不同属性或源文已有重复时不按此规则认定。不能依靠此检查识别任意词序和公式差异。导入前另核对每个变量所指、运算符、数值作用方向、引号和缩进。

#### 可选：复用已确认的研发改稿依据

`run --task-mode review` 与 `prepare-pack --task-mode review` 沿用上述 `lqa-context-v1` 本地回执，限定 `scope`、`lang`、`workbook`、`review_revision`，`writeback_approved: false`。没有视频观察时 `observations` 为空数组。可选的 `editorial_cases` 不需要填入业务表。

- 每例只在 `confirmed` 和 `reusable` 均为真时绑定。指定改前稿 `before`、用途 `text_type`、同屏 `screen` 或对白同场 `scene`；`origin`（已确认稿）与 `apply_to`（另一待校稿）分别按 `sheet/key/row/cn/target` 核对当前两行。仅同册同页、同类用途的现译，定位冲突或值已变则重新核实。输入工作簿名应唯一；英文主源和双源还要在两端各绑定当前 `reference_en`。
- `kind` 与 `lesson` 对应为 `layout / omit_repeated_label`、`function / preserve_conditions`、`style / keep_spoken_effect`。只给指定语种传原则和反例，不传改稿答案，不改词表，不产生写回权限。源文变化、可疑改短及未经确认的案例只统计。查看 `prepare_stats.json` 中 `lqa_reference_counts` 的 `editorial_bound` 和 `editorial_not_applied`。

- `text_type` 使用拆分后的小写类型头；英文主源和双源还要在两边分别提供当前 `reference_en`。绑定示例见 [范围验证](../tests/test_localization_context.py)。地区葡语必须明确区分 `pt-PT`、`pt-BR`。
- 离线比较：`scripts/run_quality_harness.py <标注.json> --review-predictions <答复.json> --json`，用唯一名称对齐 `review_cases` 与答复列表，见 [用例](../tests/test_editorial_p1.py)。替代译法未获确认时待复核，不按字符降幅验收。详见 [短译取舍](readability-abbreviation-gate.md)。

### 短稿、引导与效果核实

新单导入时按用途区分短标签、操作引导和内心独白。界面标签可从简，教学文案保留具体动作和对象。剧情校后变长可比较更直接的说法，不压掉人物语气。名称限词仅在[已确认的具体范围](WORKFLOW_OBSERVATION.md)内使用；分别计可见名称，不把程序结构计入，也不把预算当成要写满的目标。发生不可兼得的冲突时保留完整证据待裁决。

标准增强仍用全量首校、独立全量二审和原生双验收。批后用 `observe` 复核原单与实际终稿；样本用于评估选稿，不减校、不授权重跑。没有实机证据只报告估宽。

### 项目反馈和实机复测

可选，沿用 `prepare-pack` / `run` 的 `--lqa-evidence` 和 `--lqa-scope`。执行方只依据本单已有确认记录整理，不要求用户逐项填表。没有证据就沿用词表、两轮校对与保守估宽，不扫描历史单。普通入口的布局提示不等于已绑定逐格裁决。

- 单语沿用视频审计的原生导出；多语仅合并同一工作簿的导出为数组，如 `--lqa-scope 'demo@25@en,fr'`，各自的 `scope` 为 `demo@25@en`、`demo@25@fr`。一个目标列只收一份，须与地区列和明确地区的目标表头一致。登记单严格核对项目目录名和本次 `source_revision`；无法确认画面与本次源版本一致时不要套用。非登记输入能由项目 `_work` 根或布局策略确认项目时还要核目录。
- 同一任务初次准备即绑定反馈包、布局策略（含未配置）及原始范围。恢复前核对，禁止用 `prepare-pack` 覆盖运行目录。重试仅发当前语种的必要术语和提示；纯文本槽不接收整格复测稿。正式读回核对实际终稿、待复测报告与 QA 计数。历史无编号反馈仍跟进，但不能绑定为实测帧。
- `editorial_cases` 的原则只给指定行和语种，不能覆盖锁定稿。同屏不同功能或系列不套用；玩法须同功能或同主源，台词须明确同场、同说话人和同受话人。当前行有 `feature/series/speaker/addressee` 时，在案例或双方记录中明确相应原始身份。遇到未经确认、可疑压缩或换源的例子，不生成改稿指令。
- 可给本地副本增加 `project_memory`。以下是已确认的现译短按钮示例，实际记录须与本批完全相符。它只能保护这一格，不能跳过审校、术语、格式、机制或实际长度硬门禁。

```json
{
  "schema": "lqa-context-v1", "scope": "demo@25@en", "lang": "EN",
  "workbook": "game.xlsx", "review_revision": "r16", "writeback_approved": false,
  "observations": [],
  "project_memory": [{
    "sheet": "Game", "key": "reward", "row": 2, "cn": "领取", "target": "Claim",
    "role": "control", "text_type": "按钮", "screen": "Shop", "source_mode": "cn",
    "confirmed": true, "copy": "preserve", "layout": "fixed"
  }]
}
```

1. `key` 为业务 ID，`row` 为实际行号。源模式、原文、目标原值（新译留空串）、原始用途、相关屏幕、场景、功能、系列、说话人和对象须按当前输入绑定。英文作主源或参考时还要绑定有效 `reference_en`。遇到重号、缺用途、版本或证据冲突需重新核对。仅传当前目标语的必要提示；不向模型传本地回执、权限或测量明细。
2. `copy: preserve` 仅锁定已有稿；`review` 允许有依据的修改，不要求改字。`layout: fixed/flexible` 只描述控件能力，不授予改 UI 权限。对白的 `relationship` 和 `address` 按说话人到听者的方向使用，拒绝未知关系。可选 `term` 的 `source/concept_id/target/version` 必须与实际选中义项及词表记录一致。绑定的独立名称核定名和已批准变体，句中不硬套孤立词形。只改变词表版本时，`term-impact` 仅提示已绑定且受影响的格，不写共享词表。
3. 可选 `fit` 只收确认过的单行纯文本测量。按唯一 `issue_id` 对回同版视频的 `batch_id/timestamp`、屏幕、原译和可用宽度，带上控件 `control`、实际字体 `font/font_px`、文字实宽 `width_px`、`longest_confirmed: true`、依次替入的 `longest_values`（如 `[["{0}","9999"]]`）和展开后的 `rendered`。有控件列还要核对控件。未确认的上限、缺帧、复杂富文本不得当作测量。布局和组装问题只回到 LQA，不强迫改词。
4. 查看 `prepare_stats.json` 中的绑定数量和 `project_followup.json` 中的原位置、终稿、帧和复测状态。超过实宽要排查；文字变化后不继承旧测量；单帧宽度不等于全 UI 验收。QA、`verify-standard`、原单状态分列待复测数。报告或绑定数据变化会使回执失效。原生验证只代表文案与文件；若项目要求实机验收，复测未完不得按已验收外发。
5. 有项目反馈时，实际交给下一线程的 QA 也要有 `Summary` 页的 `Bound project feedback (cells)` 和 `Game retest still needed (cells)` 两个整数。多批按最终业务格计，返修必须带回该格原问题，不能用另一个问题覆盖或通过汇总清零。布局、项目名、原版本、地区、准备包或验收证据冲突时，核对原单及变更原因；不要清空断点重发已审内容。

范围与反例见 [反馈测试](../tests/test_project_feedback.py)。本功能不改视频审计源件、不授予线上写入或工作台权限。

## 稳定 API 执行补充

翻译、逐句校对和独立二审统一由中转 API 执行，不消耗正文处理的 Codex 订阅额度，不自动回退 subagent。总并发默认4、最多5，跨语言和角色共用；新增 `--task-mode review`、`resume` 和独立校对/二审配置。失败分类、逐格重试、任务锁、费用边界和验收见 `RELAY_STABLE_EXECUTION.md`。

V2 默认一审及二审批量上限 50。多语可并行时，已完成一审的语种优先使用空闲 worker 启动二审。直连 Keep-Alive 只复用连接；断连后的 POST 重试由同一个中转预算调度。

`--audit-policy all` 是默认值，要求全量独立二审时必须使用它。`risk_tiered` 只在明确允许抽检时启用，低风险 KEEP 未抽检格会单列为自动接受，不能计作模型二审。`--retranslate-marked` 只在 review 中显式启用，仅重译正向状态或显式标记的行；以当前中文为主，不传旧译、旧英文或历史种子，其余行保留原有源模式与原译基线。

动作或否定、长文或多行、已标注的剧情/公告和明确重译行即使一审为 KEEP，也必须独立二审。`audited_cells` 含复用的合格二审结果，不含自动接受；`controller_decided_cells` 含两者。准备任务时识别“校对状态”和确切的备注标记；“无需重译”等否定优先。上下文压缩须保留必用术语规则；新增、移除或调整内部引用标记在模型结果和成品读回时均拦截。

## 效率与未完成回报

按 `RELAY_EFFICIENCY_AND_REPORTING.md` 读取分阶段验收量估计剩余时间，首轮未完成和约定检查点均报告原因与下一步；不可控等待单列。初译后缓存预检用于提前发现可读性/UI/系列问题，最终预检硬阻断未清零不得导出。XLSX 采用按行分组精确写回；全部正式质量和 Excel 验收门禁保留。

## 母语校对稿与既有语言包

已有译文回收按 `NATIVE_REVIEW_BASELINE_WORKFLOW.md` 导入并裁决，不为适配空目标列的新译入口而清空完整语言包。复用本模块的 manifest、缓存 QA、精确写回和成品读回；局部接受范围显式传 `readback-gate --scope-cache <accepted_cache.jsonl>`，范围外原值/原样式另做全量保留验证。越南语共用质量策略适用于初译及两级审校，项目名称和缩写仍以实际词典为准。

## 适用范围

常规语言表按本流程执行，不设语种数、工作簿数或条数门槛。公告 DOCX 等专用载体沿用各自入口，按本次目标语种和段落完成同等两轮审校。文案按用途决定长短，审校范围按授权目标确定。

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
  --proofread-mode full --audit-policy all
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
  Z[飞书来源先导出并留档] --> A[只读核对本地源表与目标范围]
  A --> B{本批目标格}
  B -- 空白待译 --> C[历史与术语复用、去重分包]
  C --> D[API 翻译与断点保存]
  D --> E[缓存级确定性 QA]
  B -- 已有译文 --> R[保留现稿作为校对基线]
  R --> E
  E --> F{用户是否明确减审}
  F -- 否或仅催快 --> G[全量逐句首校]
  G --> H[独立全量二审含 KEEP、风险重点复核]
  F -- 明确限定 --> X[只按获准范围处理并标明实际覆盖]
  H --> Q[最终缓存 QA]
  X --> Q
  Q --> I[写回前演练]
  I --> J[精确写入本地 XLSX 目标格]
  J --> K[普通打开、样式与逐格读回]
  K --> L[核对本批验收证据、QA 摘要与复盘指标]
  L -- 另获回填授权且满足验稿条件 --> M[核对 revision、分块回填飞书并在线读回]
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
- 既有译文按 `readability-abbreviation-gate.md` 审校。指定建议短译时绑定建议列，否则以当前译文为基线。保留界面中可理解的短写和合理省略，用最短自然写法修正实际误导或语病；auditor 回退无必要的补词。关键数字、机制、术语和技术门禁继续执行。
- 审校策略版本使用 `review-v8-contextual-ui-brevity` / `audit-v11-contextual-ui-brevity`，显式续跑时隔离旧策略的 review/audit 结论。历史 checkpoint 保留，不自动重跑已完成任务，初译缓存不受此策略版本调整影响。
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
  --final-cache "<task>\_work\large_text_multilingual\deep_proofread\final_cache.jsonl" `
  --final-cache-lint "<task>\_work\large_text_multilingual\final_cache_lint.json" `
  --proofread-summary "<task>\_work\large_text_multilingual\deep_proofread\proofread_apply_summary.json" `
  --apply-dry-run "<task>\_work\large_text_multilingual\apply_dry_run.json" `
  --readback-gate "<task>\_work\large_text_multilingual\readback_gate.json" `
  --delivery-dir "<task>\交付目录" `
  --reason "provider response truncated"
```

命令会保留原失败状态和原因，登记验证证据，生成 `recovery_retro.json`，再把关键阶段收口为 `done`。深校和抽检需核对首校、独立二审覆盖、二审策略、目标语种与同一最终缓存的逐格读回；缺证据或仅有旧的审校行数时拒绝收口。此步骤不代替 Excel 普通模式验收。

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

- 正常翻译单启用 reviewer/auditor；V2 三个模型阶段使用中转 API，不启用 Codex subagent，失败后也不自动切换通道。
- review 用于已有稿，translate 用于空白目标，均默认 full/all。明确仅做基础检查的已有稿用普通 CLI。
- 输入是唯一文本、当前译文、术语命中、语境和受保护 token。
- reviewer 输出 `KEEP/FIX` 建议，auditor 独立裁决；通过主控覆盖、语义与结构校验后才精确写回，模型不直接修改 workbook。
- 中断保留已验收 checkpoint，resume 只补未完成格；同一任务目录只保留一个主控写入者。
