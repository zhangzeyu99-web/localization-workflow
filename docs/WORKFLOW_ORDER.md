# 一单一条执行记录

适用：新接的标准增强 V2 语言表。订单只协调原有工作，不能收发消息、排定巡检、启动模型、批准外发或跳过项目验收。工作流维护、整理、执行、续接、转发读取同一份记录；术语、公告、明确减项和仅转接按原专项流程，不虚构 V2 证据。旧单已验结果、在办、暂停和未绑定批次均留在原版原目录。

## 接单与交接

1. 按本机已验证入口取运行根目录。执行 `scripts/run_workflow_order.py version` 核对原生根目录、版本、代码元数据与解释器。构建标记用代码文件数量、总字节、修改时间合计检测常见漂移，不是内容证明；部署只用独立、已验、后续不再编辑的目录。更新用另一个版本，不在原目录换引擎。生产目录可用不入库的 `.local/order-runtime.json` 指向适用工作区和已核实的 version 结果（`workspace`、`runtime`），启用普通新单的登记检查。
2. 原提单号为稳定 key（小写字母、数字、下划线、连字符），版本单独记录。仅有独立授权的改版才派生新 key。先查原消息和已有任务，换线程、补断点或换文件名不能新开单。只传所在项目的订单路径、版本号、当前负责人、下一步和证据位置，不在备注里放原文、密钥或 API 配置。以下脚本从本单引擎目录执行，示例路径仅作占位。
3. 每个变更用刚读到的 `revision`。发起交接时原持有人仍负责，受让方 `accept` 后才换人。未接手时不重复开工，改派前由原持有人 `withdraw`。真实进程或锁优先。每单只允许一个活动批次；不同单仍由既有调度共享并发上限，订单锁不是全机限流器。

```powershell
$ctl = "scripts/run_workflow_order.py"
$v2 = "scripts/run_large_text_multilingual_runner.py"
py -3 -B -X utf8 $ctl watch --project $project
py -3 -B -X utf8 $ctl open --project $project --key $sourceKey --source-revision $sourceVersion --actor $intake --endpoint review_first --promised-by $agreedTime
# $order 取上条输出的 order；无承诺时间时省略 --promised-by。时间带时区。
py -3 -B -X utf8 $ctl offer --order $order --revision 1 --actor $intake --to $executor --note "原批次交接说明路径及保护范围"
py -3 -B -X utf8 $ctl accept --order $order --revision 2 --actor $executor
py -3 -B -X utf8 $ctl plan --order $order --revision 3 --actor $executor --cells $physicalCells --task-dir $runA --task-dir $runB
py -3 -B -X utf8 $ctl status --order $order
```

项目下已有 `_work` 时，唯一记录位于 `_work/.orders/job-<key>/order.json`。同目录的 `order.lock` 由操作系统短暂加锁，文件常驻不代表有进程，不能手动删除。只在授权接单后登记，不能为旧业务补造历史。目标范围来自原件，主批互斥，按业务格去重；可在 open 已知范围时直接带 `--cells` 和所有 `--task-dir`。先录入再分工或由唯一执行人直接登记均可。各批目录须在项目 `_work` 下。开始首批前检查源、术语、项目用途和授权。原生 run 参数照旧，另加：

```powershell
py -3 -B -X utf8 $v2 run @nativeArgs --order $order --actor $executor --order-revision $rev
py -3 -B -X utf8 $v2 status --manifest $manifest
```

`@nativeArgs` 用本次正常运行参数，已有稿走 review，不改变原中英列。主批都完成后确实有新返修范围，用 `repair --order ... --actor ... --revision ... --reason ... --task-dir ...` 登记独立定点批，新稿仍需两轮和读回；不增加原业务分母，不得用来重跑好稿。原生阶段失败先解决断点，不借此跳过。多槽和去重项以原位置及语种核对，禁止拿请求单元数顶替业务格数。

## 进度、延期与恢复

- 既有跟进入口只读 `watch --workspace <本地化项目父目录>`，或用多个 `--project` 限定项目。只检查新订单，不递归推断旧任务。按 `owner` 和 `offer` 分工；当前执行人在首轮无法做完、`report_now` 为真或约定时刻报告，按 `next_check_at` 提前复核，不等下一次长周期巡查。脚本本身不负责唤醒、发信或后台重启。
- 报告实际阶段、已验/剩余、原因、条件完成区间和下次检查点。只用本轮新通过格测速度；`estimated_native_at` 不含整单收尾。有同类历史时 open 传 `--tail-seconds`（最后原生批完成到整单读回的真实秒数），共用尾时只加一次。非确定等待、缺少后续批次速率时不编完工点。原生全部完成仍等最终验收。
- 超承诺、未接手 10 分钟、进度 15 分钟无心跳、无可信 ETA 且距承诺不足 30 分钟、错版、异常、验收超时及约定检查点单列。查状态不等于已汇报。实际已报后才用 `report --order ... --actor ... --revision ... --reason ... [--next-report-at ...] [--promised-by ...]`，默认下一次 30 分钟，用户指定优先。同故障不重复催，到期、升级或换阻断应报。原生 record-report 对有绑定的批次使用同一条记录。
- 正常进程、退避期、用户暂停、待接手和已验收禁止重开。已停且有等待事项，用 `hold`，有明确依据后 `release`，两者均带当前身份、版本、理由。仅 `resume_once` 可在确认进程退出、控制器和全局额度可用后由当前负责人直接执行原生 resume；不清缓存、不提并发、不自动重置请求预算。只有通过原控制器发出的请求才计入实际调用。额度、鉴权、语义、源冲突、失联、重复失败先查因。丢失清单、证据漂移或源变更不能盲重试。
- `diagnose` 或重开已耗尽预算时须另附 `--diagnosis` 指向原工作目录已有的本轮诊断 JSON：`key/source_revision/revision/manifest` 逐项对应、`confirmed_idle: true`、`resolution` 写实际解决依据。仅批准重新开启失败预算时记录 `retry_failed: true` 并显式传 `--retry-failed`。真实等待未解决不填。无绑定的旧清单看 `coordination.original_cwd` 和原执行日志，核对后由原版处理。

```powershell
py -3 -B -X utf8 $v2 resume --manifest $manifest --order $order --actor $owner --order-revision $rev
```

## 验收与收尾

批后需要比较实际选稿、交接等待与免催率时，按[原单对照与耗时](WORKFLOW_OBSERVATION.md)离线读取。新主批在封存输入时选样。没有预选记录的旧单只做回放，不为收集样本迁移或重跑。

**异常收尾。** 原生先完成而订单进程意外退出时，不重新发请求。核对进程和绑定后，按原流程先通过 `verify-excel` 与 `verify-standard`，用 `reconcile` 复验后补记已完成。首次准备失败且无清单、无请求、无断点时，可用同一命令加 `--new-task-dir <新空目录>`，保留旧目录证据和订单总量，不能用它替换已有进度。两种操作都须当前持有人、最新 revision 和实际原因。

```powershell
py -3 -B -X utf8 $ctl reconcile --order $order --actor $owner --revision $rev --manifest $manifest --reason $confirmedReason
```

**恢复边界。** 目标语言、主源、full/all 策略、输入包和三角色服务身份都在请求前核实。未签收、同单同输入主批重叠、未结束的退避、同路径改模型均拒绝。仅轮换密钥时状态可显示 `check_provider`，由原执行器在本地比较角色身份；身份相同才按原条件续跑，状态查询不读密钥。已绑定的清单不再用 prepare、prepare-pack 或 record-smoke 覆盖。多批未全部校准时只报已测批次的风险；完成后的下一检查点不得晚于预计读回上界。

`native_done` 后依次按原流程核每个主批和返修批的 verify-excel、verify-standard、最终稿、技术结构、项目规则、正式 QA、视觉和 Excel 普通打开逐格读回。主批覆盖总数校验不能替代逐格映射。用原 `publication.json` 和独立送达回执，各在现有结构的 `coordination` 中带以下字段（或等价顶层字段），由原验收与交付程序从真实结果提取。不得为补字段假造审批、沿用别版或手填通过。

| 记录 | 约束 |
|---|---|
| 两者共有 | `key, source_revision, readback_verified: true, files`。files 只含正式件（审阅单为候选），按实际路径、size、mtime_ns 与原生 `_file_version` 绑定。 |
| `local --receipt <publication.json>` | `target_cells, reviewed, independent` 均等于原始物理格数，`hard_blockers: 0, pending: [], project_gates_verified: true, qa`（QA 绝对路径），`status: accepted_local` 或 `accepted`。仅 `review_first` 可记 `accepted_local_candidate`。重新核实所有原生独立证据，不代替项目最终稿检查。 |
| `delivered --receipt <实际回执>` | 只用于事先获准的 `endpoint: forward` 或 `writeback`；需原文件对应、`authorization_ref, receipt_id, target_verified: true`，由唯一经办人核对正确会话和回下载件或对应远端表版本及范围。 |

两命令都需 `--order、--actor、--revision`。仅本地单到 `local_accepted`；先验稿到 `awaiting_user_review`，不能外发。直发/回填单由对应经办人接手，`awaiting_receipt` 先查是否已经交付，缺回执不重发。送达回执必须独立，不能复用 publication；内外层指示失败、未决、错版或原生证据变化均不放行。只有真实读回才记 `delivered`，回执变化标待核，不重发。工具不提供对外权限。
