# 本地化质量回归 Harness

## 目标

这个 harness 用来防止“越跑越差”。它不替代翻译流程，而是在最终交付前固定检查两件事：

- 旧问题不能回来。
- 新规则不能误伤已确认可用的好译文。

最终交付以本 harness 为统一 gate。`process_language.py` 可以继续负责机审、自动修复和报告生成，但不能单独作为最终放行依据。

## 富文本显示和变量保护

`strip_tags_and_vars` 提取玩家可见文字。`#{…}` 与 `#L{…}` 共用花括号配对，键中嵌套的逗号不分隔正文。外层残缺时仍识别后续完整宏。`extract_vars` 保留两类宏各自的变量和容错规则，切勿用显示文本代替原串核对变量。

运行 `python -m pytest -q tests/test_text_normalize.py tests/test_quality_harness.py` 检查相邻宏、残缺外层、转义和大小写。性能比较要分别看普通文字、密集宏和嵌套宏。已知带小写嵌套键的句首仍可能触发 `leading_lowercase`，保持原提示并结合语境复核。

## 当前回归问题库

用于固定以下质量回归类型：

- 占位符损坏：`[v0]` 被改成 `0`。
- HTML 实体泄漏：`Rare&#39;s`。
- 内部 token 泄漏：`ZXN37Q`、`AM4HUITL`、`SAAI##1DIT`。
- 井号代码缩写：`#BRUL`、`#FRUL`、`#DA##1##2`。
- 字母和占位符硬粘连：`S##1##2`、`L##1##2##3`、`##1Employed##2`。
- 不可读缩写：`PERR`、`DTT`、`IJA`。
- 截断词：`Logi time`、`Plea ente corr char`。
- 错误提示滥用 Title Case：`Too Many Roles`、`System Error`。
- 孤立英文所有格：`’s poisonous tongue...`。
- 句首小写异常：`double red liquid.`。
- 全角符号残留：`System error！`。
- 问号被破坏成多余引号：`What's wrong, Nora"`。
- 非问句分隔符被编码污染成问号：`Tank ? Basic Attack I`。
- 字面量 `\n` 被写成真实换行。
- JSON 尾部多字符、未转义引号、截断、多根、重复键及非标准常量；解析通过后仍检查源容器路径、固定值和逐叶技术 token，不能仅比较占位符数量。
- 人名/角色名近似但不一致：术语表是 `Aria`，译文写成 `Arya`。
- 通用术语未命中：术语表是 `战机 -> Warplane`，译文写成 `Fighter upgrade`。
- UI 短文案超预算：`领取奖励 -> Claim all rewards now immediately`。
- 连续编号词条混译：同一中文词根如 `消灭怪物-#` 不能混用 `Kill Monsters-#`、`Destroy monsters-#` 和 `Kill monsters -#`。

同时保留反例，避免误杀：

- `7-Day Login` 属于功能名，可以 Title Case。
- `Battle Pass` 属于功能名，可以 Title Case。
- 有显式文本类型的标题可保留 Title Case，即使中文含“警告/错误”等字；不把标题当系统提示改小写。正文表头仅识别 `文本类型`、`文案类型`、`text_type`、`TextType`，可用值为 `title/chapter_title/quest_title/skill_name/item_name/feature_name` 或 `标题/章节标题/任务标题/技能名/道具名/功能名`。无正文类型时可复用术语表精确整词的技能/地名/建筑分类，不另做分类或把含该词的整句当名称；显式未知值、系统提示和对白仍检查，不凭资源 ID 或自由备注豁免。该类型只影响 Title Case 规则，缩写、数字、占位符、标签、术语与语义检查仍执行。
- `HP`、`ATK`、`PVP` 等稳定游戏缩写允许保留。
- `##1 and ##2 others were reassigned` 这类占位符开头句子不按普通句首小写拦截。
- 普通 `[领取]`、BBCode、`{count}` 及 `[{0}]` 不是 JSON，不因括号外观被强行升级为结构化内容；有效源 JSON 容器才约束目标 JSON。明显损坏的 JSON 源单独报告，不能归咎译文。

JSON 专项硬错误为 `source_json_invalid`、`target_json_invalid`、`json_structure_mismatch`、`json_value_changed`、`json_string_missing` 和 `json_token_mismatch`。`utils/structured_text_template.py` 提供同一校验，供初译、审校/二审、`cache-lint`、workbook harness 和 `readback-gate` 共用；所有接受/回退分支都校验最终选用文本。结构校验不替代语义审校，也不自动修复源文标签。

通用 JSON 门禁逐字符串路径保留标签原串、属性和顺序，并核对每个格式作用域内独立 `<@n>` 的次数。为日期、时间和数量自然语序在同一作用域换序不算损坏；跨路径、跨颜色/标签实例搬移仍阻断。程序托管模板重建及分槽审校保持既有精确 token 顺序契约，不因此允许模型重建结构。

## 使用方式

只跑固定回归集：

```powershell
python scripts\run_quality_harness.py fixtures\quality_regression.json
```

扫描一个或多个 workbook：

```powershell
python scripts\run_quality_harness.py fixtures\quality_regression.json `
  --workbook "C:\path\to\final-ui.xlsx" `
  --workbook "C:\path\to\final-language.xlsx"
```

Workbook 扫描必须真实命中语言表行。`rows_scanned=0` 会被视为失败，不能把空扫描当作 QA 通过。扫描使用非只读方式打开 workbook，以便更接近交付前真实 Excel 状态。通用扫描会跳过 `术语表` / glossary sheet 和审计/裁决类辅助 sheet，避免把词典里的 Title Case 术语或返修记录当正文错误误杀。

QA 会自动读取 workbook 内置术语表、同目录术语表，以及常见输出目录上一级的术语表；用户指定最新版时必须显式传 `--term-base "C:\path\to\terms.xlsx"`，避免自动发现旧版。未指定时才使用自动发现。

术语默认是强约束。术语表里未显式标记为软参考的条目，正文命中中文术语时必须使用标准译法；例如 `战机 -> Warplane` 不能输出为 `Fighter`。`分类/category/type` 显式含 `soft`、`generic`、`common`、`参考`、`泛词`、`通用词` 的条目会降为软提示；当术语表没有分类列时，`获得`、`需要`、`成功` 这类明显泛词也会自动降为软提示，统计但不阻断。

术语命中不能只做子串包含判断。中文术语处于引号或 `术语·标签`、`术语 - 标签` 等结构化名称段时，目标语名称段包含主译但还带有额外修饰词，会生成 `term_superstring_drift_candidate` 并送入 AI 语境复核。例如主译为 `Scorpion Lair` 时，`Venom Scorpion Lair - Difficulty` 需要复核，`Scorpion Lair - Difficulty` 正常通过。该检查不机械删词，必须由审校判断额外文字是旧译残留还是必要语义。

如果自动发现或 `--term-base` 指定的术语表里存在 `分类` 含 `人名`、`角色`、`person`、`character`、`name` 的条目，harness 会把这些条目作为人名强约束。正文命中中文人名时，目标译文必须使用术语表里的英文名；例如 `艾莉娅 -> Aria` 不能输出为 `Arya`。

短 UI 长度也在 workbook 扫描中执行。`ui_length_overflow` 是 hard gate，`short_text_length_watch` 是软提示。当前 hard 预算：英语/泰语 `min(32, max(10, source*2+14))`，越南语/印尼语 `min(34, max(12, source*2+15))`。支持的 QA 语言代码包括 `en`、`th`、`vi`、`idn`、`fr`、`de`、`tr`、`es`、`pt`、`ru`；全量翻译 harness v1 支持 `en`、`th`、`vi`、`idn`。

术语表明确分类为技能名、地名或建筑名时，workbook 扫描会统计 `skill_name_word_count_watch`、`location_name_compactness_watch`、`building_name_compactness_watch` 和 `name_translation_collision_watch`。这些检查默认是软预警：用于把英语超两词技能名、超两个核心词地名、未适配移动端地图 UI 的建筑名及不同中文专名撞名送入 AI/人工复核，不直接机械修改，也不因合理的自然专名阻断交付。建筑正式名优先不超过 2 个核心词 / 18 字符；有独立地图标签时目标不超过 14 字符，等级和阶级优先拆成 UI 徽标。详细规则见 `UI_NAME_TRANSLATION_STANDARD.md`。

输出 JSON：

```powershell
python scripts\run_quality_harness.py fixtures\quality_regression.json --json
```

## 改名与跨行一致性

既有文本改动且有历史表时，在最终成品上追加只读检索：

```powershell
python scripts\run_quality_harness.py --workbook "C:\path\to\final.xlsx" `
  --lang en --term-base "C:\path\to\latest-terms.xlsx" `
  --history "C:\path\to\approved-history.xlsx"
```

- 普通成品复扫按实际任务选择 `--source-mode cn`（默认）、`cn+en` 或 `en`。后两者只适用于非英语目标，须有唯一英文参考列；仅明确全批英文主源时用 `en`，逐行核对有效英文，避免仅据中文参考触发相反的玩法关系。技术格式仍核对源列。混合主源分批核验，V2 用绑定位置、ID、中英原文的 `readback-gate --scope-cache`，不要以切换主源消除告警。
- `--history` 可重复，只打开显式指定的历史表，保留命中当前译文的源文及位置证据。不翻译历史表、不调用模型、不写 workbook；不传参数时不扫描历史表。
- `source_drift_tm_conflict`：长度至少 12 字符的当前译文，在历史表对应不同中文时提示复核。它只能找“异源同译”，不是确认改名的证明；长度较短、改过字词或不在指定历史表中的旧译不在此检测范围内。标点变化、自然同译等仍可能产生合理候选，需逐项裁决。
- 同文件同 sheet、短中文 UI、至少两个不同编号的罗马系列或只改变一个等级数字的同条件任务，比较目标词根/格式。混用 `Lv. 9+` 和 `level 11 or above` 报 `ui_series_inconsistency`；编号缺失或错误报 `series_number_mismatch`。以上/以下条件、不同 sheet、重复同号行不强行分组；不跨句型猜同义系列，不自动选多数译文。
- 术语表无分类列时，备注完整值“人名、角色名、英雄名、人物名、怪物名、Boss、NPC、character name、person name”映射姓名分类；显式分类优先。普通备注不升级为姓名约束。普通扫描和大文本分包使用同一映射。
- 人名约束若与普通词语境冲突，记录原始检测和裁决依据，不为归零强行改正常大小写或覆盖用户术语表。机审结果与语义审校结论分别报告，不能将结构 QA 通过说成全量深校通过。

## 全角与客户端标点兼容

- 这里的 ASCII 兼容是“已知不兼容标点转为普通键盘标点”，不是文件转码，也不是只允许 ASCII 字符。比如 `Don’t` 改为 `Don't`、`“Text”` 改为 `"Text"`、`…` 改为 `...`、`＆` 改为 `&`。西葡语的 `ñ、á、ç、ã` 和 `¡¿` 保留，不删除合法语言字符。
- 拉丁字母目标语言检查 Unicode 全角字母、数字、符号及常见 CJK 标点，不再只枚举逗号、句号等少量符号。合法重音字母不是全角字符，不得删除或 ASCII 化。
- 英语默认采用客户端兼容策略，`’ ‘ “ ”`、Unicode 破折号和省略号报告 `incompatible_punctuation`；正式表面修复只替换明确映射字符，不重译句子。项目允许排印标点时可显式传 `--punctuation-mode typographic`。
- 非英语默认只做全角检查；若项目客户端明确要求 ASCII，workbook harness、`cache-lint` 和 `readback-gate` 均传 `--punctuation-mode ascii`，保证写回前后执行同一规则。
- JSON、标签属性、变量、占位符和程序 token 不直接改写。结构化内容按既有纯文本槽流程处理，修复后原位回填并核对结构。
- 这些检查和明确映射修复在本地运行，不增加模型调用或要求重译已通过的整条文本。文本门禁通过不能代替客户端字体与排版实测；未在游戏内复测时不得声称显示问题已完全解决。

## 判定规则

固定 fixture 要求实际问题类型和 `expected_issues` 完全一致。这样既能防漏检，也能防误报。

Workbook 扫描默认把以下问题当阻断项：

- `variable_missing`
- `variable_extra`
- `variable_order`
- `bbcode_open_mismatch`
- `bbcode_close_mismatch`
- `bbcode_unclosed`
- `bbcode_color_mismatch`
- `newline_mismatch`
- `chinese_residue`
- `term_missing`
- `term_partial_hit`
- `term_capitalization`
- `ui_length_overflow`
- `opaque_abbreviation`
- `clipped_word`
- `title_case_overuse`
- `internal_token_leak`
- `hash_code_abbreviation`
- `placeholder_compaction`
- `placeholder_word_glue`
- `html_entity_leak`
- `orphan_leading_clitic`
- `leading_lowercase`
- `punctuation_corruption`
- `fullwidth_punctuation`
- `person_name_term_mismatch`
- `numbered_term_inconsistency`
- `ui_series_inconsistency`
- `series_number_mismatch`

以下问题会统计但默认不阻断：

- `short_text_length_watch`
- `term_soft_missing`
- `term_soft_partial_hit`
- `term_soft_capitalization`
- `term_superstring_drift_candidate`
- `source_drift_tm_conflict`

## 维护规则

每次发现新的质量问题，必须补两类用例：

- 坏例：这个问题必须被拦住。
- 好例：相似但合理的译文不能被误杀。

例如新增“标题式大小写滥用”时，同时加入：

- 坏例：`Too Many Roles`。
- 好例：`7-Day Login`、`Battle Pass`。

## 当前回归结果

验证命令：

```powershell
python scripts\run_quality_harness.py fixtures\quality_regression.json
```

结果：

- fixture cases：78
- passed：True

说明：`issue_counts` 里仍会统计 fixture 里的故意坏例；只要 `passed=True` 且没有 `workbook_issues`，就表示 workbook 通过当前 harness。Workbook 扫描的空扫描失败和 glossary sheet 跳过逻辑由 `tests/test_quality_harness.py` 覆盖。
