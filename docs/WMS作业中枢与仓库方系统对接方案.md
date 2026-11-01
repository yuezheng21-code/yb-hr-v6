# WMS 作业中枢与仓库方系统对接方案

适用：总经理、运营总监、驻仓经理、IT。日期：2026 年 11 月。
目的：把我们自己的 WMS 改成一个**作业中枢**：仓库方（海外仓、电商仓）的 WMS / ERP 按工作包把工作内容推给我们，我们派人、执行、留证据，再把结果同步回仓库方系统。同时说清楚**公司主系统（HR）和 WMS 各管什么**。姊妹篇：`docs/逆向处理与售后维修专项方案.md`（退货和维修专项）。
⚠ 本文是方案说明，不是法律意见。外部资料大多来自搜索结果摘要：apidoc.lingxing.com、developer.winit.com.cn、developer-docs.amazon.com、gesetze-im-internet.de、eur-lex.europa.eu 在本次研究时无法打开。接口细节（签名算法、限流、令牌有效期）必须在接第一家客户前，按官方文档或客户给的沙箱核对。标「需确认」的地方都写了找谁确认。
评审阶段的在线核对没有做成（搜索额度用完；it-recht-kanzlei.de、lxgesetze.de、arbeitsagentur.de、gesetze-im-internet.de、eur-lex.europa.eu 要在会话网络设置里放行），评审补充的法律意见基于模型知识。以下几条写进合同前必须核对原文：维修合同的定性（§ 631 / § 611 BGB）和 § 632 Abs. 3、§ 475e Abs. 5 BGB（新）、§ 117 HwO、§ 648 BGB、§ 640 Abs. 2 BGB、ESPR 对「未售出产品」的定义是否包括撤回退货。

相关设计：`wms/OUTSOURCED_OPERATIONS.md`（模式 A / B / C）、`wms/PARTNER_WMS_TEMPLATE.md`（每仓一套部署）、`wms/EU_CROSS_BORDER_OPERATING_MODEL.md`（数据白名单）、`docs/WMS对接HR说明.md`（对接码）。

---

## 一、结论先说

1. **在仓库方的仓库里，我们的 WMS 不再记第二本库存账，而是做作业中枢**：只做执行层，相当于 WES（作业执行系统）加 LMS（人工管理系统）。仓库方的 WMS / ERP 仍是库存和订单唯一的主账。我们接它推来的工作，拆成任务，派给自己的人，在 PDA 或工位上执行并留证据，再把结果写回仓库方系统。只有货在我们手里的地方（自营仓、CDW 自己的维修车间）才用完整 WMS 当库存主账。这和 `wms/OUTSOURCED_OPERATIONS.md` 里的模式 B 一致。
2. **分工一句话**：主系统（HR）管**谁来做、能不能做、多少钱**：客户、合同、工作包、价格、SOP 库、资质、派人、工时、工资、账单、SLA。WMS 管**做什么、在哪做、怎么做、做完的证据**：标准工单、任务、工位、PDA、证据、连接器、回传、对账、逐件记录。两边之间只传工作包代码、任务状态、工号和数量，不传 SKU、序列号和终端客户数据。`wms/EU_CROSS_BORDER_OPERATING_MODEL.md` 的白名单规则保持不变。
3. **内部只有一种标准工单，外部每家仓库方一个连接器。** 仓库方用的系统各不相同：领星、易仓、马帮、JTL、Xentral、SAP、自研系统，或者只发 Excel。每家配一个适配器，负责翻译成标准工单。接入分三步：
   - 先做**文件通道**（SFTP 或邮件里的 CSV / XLSX）。任何仓库方今天就能用，而且 `wms/main.py` 的 `BULK_MODULES` 已经有退货、销毁、售后理赔等导入模板。
   - 再做**领星 WMS** 和**易仓 WMS** 的接口适配器。前提是仓库方提供后台（「服务商」）接口文档和沙箱。
   - 同时把我们的开放 API 做成**海外仓式接口**，这样只会调海外仓接口的 ERP 也能直接推单给我们。
4. **回传要可靠，也要能对账。** 每条回传都带幂等键，走多目标出站队列；仓库方确认收到，才算「已同步」。每天按工作包核对五个数：收单、派工、完成、回传成功、开票。**有争议的行不开票**：仓库方拒收或提出具体缺陷的行冻结；技术原因回传失败、或仓库方在约定期限内没提出缺陷的，照常开票（规则见 3.8）。这样账单能和仓库方系统对上，仓库方也不能靠不发确认来拖住我们的收款。
5. **合规要在设计时就做进去。** 承揽项目（Yuan Bo）和服务合同项目（CDW）里，仓库方系统只把工作推到**工作包或单据这一层**，派给哪个人由我们的调度员决定；仓库方只看结果，看不到我们的人和工时。只有 Rental 579 的派遣项目，客户才能直接给具名工人派活。这条线要在系统里做成硬规则，依据见 [BA Fachliche Weisungen AÜG](https://www.arbeitsagentur.de/datei/fw-aueg_ba026870.pdf) 和 [IHK München Merkblatt Fremdpersonal](https://www.ihk-muenchen.de/ihk/pictures/Recht-Steuern/MB_Fremdpersonal.pdf)。
6. **现在缺的关键部件**：
   - 外部系统、ID 映射、拉取游标这几个模型：`OUTSOURCED_OPERATIONS.md` 第 8 节规划过，代码里没有。
   - 出站队列只推给 HR；webhook 只能按货主订阅。
   - HR 到 WMS 没有下行通道（现在只有 SSO 吊销调用），工作包、映射表、资质快照都送不过去。
   - WMS 的任务、扫码、退货鉴定不检查工作包和合同模式，派遣员工在 PDA 上可以直接做承揽的活。
   - HR 的作业接口收不到 SOP 和技能，也不向来源回报。
   - 派工时不查技能和资质；SOP 没挂到工作包和任务上，也没有不可改的修订版本。
   - 退货和增值作业不会推到 HR 变成作业任务。
   详见第六节。
7. **建议顺序**：
   - **P0** 打地基，不依赖任何仓库方接口：HR → WMS 下发通道、标准工单、文件通道、资质门禁（含 WMS 侧门禁）、不可改的 SOP 修订挂到工作包、账单按工作包定价。
   - **P1** 接第一家仓库方的接口（看客户实际用领星还是易仓），加上回传和对账。
   - **P2** 退货和维修的逐件记录与回传（见姊妹篇）。
   - **P3** 更多连接器和平台退货接口。

---

## 二、两种角色：库存主账 vs 作业中枢

| | A. 库存主账（完整 WMS） | B. 作业中枢（执行层，WES / LMS） | C. 纯劳务（不用我们的 WMS） |
|---|---|---|---|
| 库存和订单的主账在谁那 | 我们 | 仓库方 WMS / ERP | 仓库方 |
| 我们的 WMS 做什么 | 订单、库存、库位、计费、货主门户（OMS） | 接收工作 → 拆任务 → 执行并留证据 → 写回仓库方。只记执行账，每天和仓库方对平 | 不用。仓库方的作业报表导入 HR，用来算工资和开票（`backend/services/ops_ingest.py` 的 `SYSTEM_PRESETS`） |
| 向谁收费 | 自营海外仓的仓储和操作费：货主（WMS 预付余额，`wms/ext/billing.py`）。CDW 车间的维修和测试：由 HR 开票（CDW 抬头、编号、DATEV），WMS 只把计费事件推给 HR，不扣余额 | 委托方（仓库方或卖家，见 8.4），由 HR 按工作包价格开票 | 仓库方，由 HR 开票 |
| 典型场景 | 自营海外仓；CDW 自己的维修车间（设备在我们手里，要逐件记序列号） | 在海外仓或电商仓里承包退货区、增值区、卸柜，或者某个货主、某几类作业 | Amazon、TEMU 相关现场，只派人，用仓库方的 PDA |
| 合同模式 | 仓储 / 物流合同；维修签 CDW 服务合同 | Yuan Bo 承揽合同或 CDW 服务合同，都由我方指挥 | **默认用 Rental 579 派遣。** 只有同时满足以下 5 条，才可以签 Yuan Bo 承揽：① 仓库方 WMS 把任务下发到我方班组账号或组长账号，不发到个人登录；② 谁做哪一件、顺序和节奏，由我方组长决定；③ 设备另签租用或提供条款，或者用我方 PDA；④ 作业范围能单独划开，按件或按柜计价；⑤ 仓库方的作业报表按班组汇总导入，不用来评价个人。有一条不满足，就改签派遣或者不接。需确认：Rechtsanwalt（Arbeitsrecht） |
| 要特别注意 | 我们可能变成「履行服务商」（Fulfilment-Dienstleister），要查货主的 ElektroG、BattDG、VerpackG 登记，产品安全上也可能要担责（见第八节和姊妹篇） | 仓库方系统只能派到工作包，不能派到人 | 工人登录仓库方 PDA、由仓库方 WMS 逐条下发下一件、用仓库方设备、仓库方报表按作业员记录，这几条正是 BA 判断「隐性派遣」的典型迹象（系统派活也算指令）。所以默认派遣，AÜG 的全部义务都要履行；签承揽必须满足左边 5 条 |

**怎么选（按顺序问四个问题）**

1. 货在谁的系统里记账？谁对货主负责？如果是仓库方，就是 B 或 C。
2. 仓库方愿不愿意、能不能把工单推给我们，并接受我们写回结果？能，就用 B。不能，只让我们用他的 PDA，就用 C，我们只导入作业报表。
3. 作业要不要逐件记录（序列号、测试、维修、照片），而仓库方系统里没有地方放？要的话，这部分在我们的 WMS 里做逐件记录（B 的增强版），仓库方只收结论和汇总。设备送到 CDW 车间的，用 A。
4. 合同是不是派遣？是派遣，客户自己指挥，一般用 C。B 只用于承揽和服务合同。同一个工作包里不能混用派遣人员和承揽人员。`backend/routers/work_jobs.py` 的 `_require_placed` 只管 HR 的作业任务。WMS 的 WorkTask（`/api/v1/tasks/{id}/transition` 允许该实例任何 worker 账号接未指派的任务）、扫码（`/api/v1/scans`）、退货鉴定（`wms/ext/returns.py` 的 inspect_return）现在都不检查工作包和合同模式，要在 P0-4 补上；补上之前，同一个 WMS 实例里不同时安排派遣员工和承揽员工。

**名词**：WES（Warehouse Execution System）负责在 WMS 之上编排和下发作业任务；LMS（Labour Management System）负责记录人工、标准工时和绩效。模式 B 里，我们的 WMS 同时承担这两个角色，库存主账留在仓库方。

---

## 三、目标架构

### 3.1 总图

```
仓库方 WMS / ERP（库存和订单主账）
   │ ① 下发：接口拉取 / webhook 推送 / SFTP-CSV / 邮件 XLSX / EDI
   ▼
连接器层（每家仓库方一个适配器：认证、字段映射、限流、游标、去重、范围过滤）
   ▼
标准工单（Canonical Work Order） ◄── ② 映射：工作包 + 作业代码 + SOP 修订 + 所需技能（HR 经下发通道送来，P0-8）
   ▼
HR 主系统：派人 ③ 调度员按工作包、合同模式、资质，把作业派给具体的人
   ▼
WMS 执行 ④ PDA / 工位：扫工牌开工、SOP 步骤、检查项、必拍照片、测试记录、计时
   ▼
回传层 ⑤ 多目标出站队列 → 适配器 → 仓库方系统；仓库方确认 = 已同步
   ▼
对账 ⑥ 每天：收单 / 派工 / 完成 / 回传 / 开票 五个数对平；差异进审核池
   ▼
HR：工时、计件、SLA 月报、账单（有争议的行冻结，规则见 3.8）
```

连接器装在**该仓库自己的 WMS 实例**里，每个客户仓一套部署（`wms/PARTNER_WMS_TEMPLATE.md`）。仓库方的密钥只存在那套 WMS 里，不进 HR。HR 和 WMS 之间继续用现有的对接码通道（`backend/models/wms_link.py`、`docs/WMS对接HR说明.md`）。

**注意：现有对接码通道只有 WMS → HR 方向**（outbox、`wms/ext/hrjobs.py`、`wms/ext/hrkpis.py`）。HR 对 WMS 唯一的调用是 SSO 吊销（`backend/services/wms_sso.py:86` 起的 `revoke`）。本文里所有「HR 以快照同步给 WMS」的地方（映射表、工作包快照、资质快照、派工名单）都依赖一条还不存在的 HR → WMS 下发通道，见 P0-8。

### 3.2 连接器：仓库方 → 我们（下行）

| 通道 | 适用 | 我们怎么做 | 现有基础 | 难度 |
|---|---|---|---|---|
| 接口拉取（polling） | 大多数系统。领星 ERP、易仓、Afterbuy、plentymarkets 都没找到对所有用户开放、有文档的 webhook，Xentral 的 webhook 还在测试阶段（[Xentral](https://developer.xentral.com/reference/webhooks)、[plentymarkets](https://developers.plentymarkets.com/en-gb/developers/main/how-to-event-procedures.html)） | 游标按 updated_at 记，每次往回多拉一小段时间防漏单；按外部单号 + 版本去重；每个连接器单独限流（令牌桶），收到 429 就退避重试 | 平台适配器的写法（`wms/ext/platforms.py`：按平台 + 单号去重，重复拉取不重复建单） | M |
| webhook 推送 | 仓库方系统有推送时 | 推送只当「叫醒」信号：收到后回源再读一次再处理，防止伪造和乱序 | 我们自己发 webhook 的签名和重试（`wms/ext/openapi.py`） | S–M |
| SFTP / CSV | 任何系统，包括只有 Excel 的仓库方 | 每家客户一份列模板（分隔符、编码、列名映射），流程是预览 → 提交 → 错误行 CSV 退回 | `wms/main.py` 的 `BULK_MODULES`：退货、销毁、售后理赔、入库、上架、盘点、拣货、出库模板；JTL-FFN 也用同样的模板方式（[JTL 数据交换](https://guide.jtl-software.com/en/jtl-fulfilment-network/online-sellers-without-jtl-wawi/importing-inbounds-via-data-exchange/)）。**注意**：公共列里有 `assigned_employee_no`（`wms/main.py` 的 `BULK_COMMON_FIELDS`），会原样写进 `WorkTask`，等于仓库方今天就能通过文件点名派人，和 3.5 的硬规则冲突，P0-2 要改 | S |
| 邮件 XLSX | 仓库方每天发邮件派活 | 派活邮件进**该仓 WMS 实例的收件通道**（或 SFTP 目录），附件进入和 SFTP 同一个导入流程。**不进 HR 部门邮箱**：附件里有 SKU 和客户数据，按白名单不能存进 HR | HR 的 IMAP 只读同步（`backend/services/mail_sync.py`）会把附件存成 HR 的 FileBlob，只是不解析内容、也不转进导入流程。所以已经发到 HR 邮箱的派活邮件只转发、不保存附件；WMS 侧的收件通道要新做 | S–M |
| EDI（EANCOM） | 大零售商、SAP 体系 | 收 DESADV（发货通知 / ASN）；回 RECADV（实收确认，含差异）、INVRPT（库存报告）。每家伙伴都有自己的实施指南（[GS1 EANCOM](https://gs1.org/sites/default/files/docs/eancom/ean02s4/part1/part1toc.htm)、[MediaMarktSaturn DESADV](https://edi.mediamarktsaturn.com/files/MMS_EDI_DESADV_GUIDELINE.pdf)） | 无 | L |

**下行的四条规矩**（沿用 `wms/OUTSOURCED_OPERATIONS.md` 第 2–3 节）

- **范围过滤**：按合同约定的货主、库区或库位、作业类型过滤，范围外的单不接，并记审计日志。一张单跨范围时，默认整单退回仓库方，避免账目不清。
- **幂等**：每条消息都带仓库方单号 + 版本号或序列号，重复推送不会重复建单。
- **ID 映射**：维护外部 ID 和本地 ID 的对照表，我们内部不改仓库方的编码。
- **顺序与取消**：同一张单的消息按序列号依次处理，乱序的先暂存。取消和拦截优先级最高。作业已经开始才被取消的，生成一条异常给调度员。已完成的部分按正常单价全额计费。未完成部分：承揽合同下仓库方可以随时取消，但要付约定报酬减去我们节省的费用（§ 648 BGB；没有另外约定时，推定为未完成部分报酬的 5 %）；合同里可以约定固定的工单取消费。现有 `WorkPackage.cancel_fee_pct` 只管已预约的班次或柜子在通知期内取消（`backend/models/domain.py:154`），工单取消要新增字段。条款要写进合同，需确认：Rechtsanwalt。

### 3.3 标准工单：字段

工单**只描述结果**：做什么、哪些货、标准是什么、什么时候交、按哪个价格项算。**不点名工人**。这本身就是承揽合同站得住的证据（见第八节）。

| 字段 | 含义 | 例子 / 说明 | 必填 |
|---|---|---|---|
| `external_system` | 仓库方系统登记号 | 例：某仓库方的领星 WMS | 是 |
| `external_doc_type` | 单据类型 | ASN、出库单、退货单、增值单、维修单、销毁单 | 是 |
| `external_doc_no` + `external_version` | 仓库方单号和版本 / 序列号 | 两者合起来就是幂等键 | 是 |
| `owner_code` | 仓库方系统里的货主代码 | 用来过滤范围，也用来做逐件记录 | 是 |
| `warehouse_code` | 我们的仓库代码（HR） | 决定派到哪个现场 | 是 |
| `work_package_code` | HR 工作包 | 决定价格、SLA、谁能来做 | 映射后必填 |
| `task_type` | 作业类型 | 卸柜、收货、上架、拣货、打包、退货鉴定、维修、换标、销毁 | 是 |
| `operation_code` | 作业代码 | 对应 `WorkPackageRate.operation_code` 和 HR 的 `OperationType` | 映射后必填 |
| `lines[]` | 明细 | SKU / FNSKU / LPN / 序列号、预计数量、平台预处置码（如 Amazon 移除单的处置） | 视类型 |
| `required_evidence` | 必须的证据 | 照片类型和张数、视频、测试记录 | 视工作包 |
| `sop_revision_id`（附 `sop_code` + 版本号 + 内容哈希） | 适用的作业规范 | 派工时冻结 SOP 修订表里一条不可修改的修订（P0-5） | 是 |
| `required_skill` + `min_level` | 所需技能和最低等级 | 来自 HR，按作业类型配置 | 视作业 |
| `earliest_start` / `due_at` / `priority` | 时间窗和时效等级 | `priority` 只能取合同约定的时效等级（标准 / 加急，加急按 RUSH 计费），不能逐单排序；`earliest_start` 只表示货最早可处理的时间。作业顺序和节奏由我方调度决定。SLA 从接单时刻起算 | 是 |
| `result_spec` | 结果要求（文字） | 只写结果要求，**不写对人的指令** | 否 |
| `attachments[]` | 仓库方附件 | 文件链接 | 否 |
| `contains_personal_data` | 是否含终端客户数据 | 含的话必须先签 AVV（第八节） | 是 |
| `status` | 内部状态 | 见下表 | 系统填 |

**状态口径**（把两边现有的状态对齐）

| 标准工单 | WMS `WorkTask`（现有） | HR `WorkJob`（现有） | 回传 |
|---|---|---|---|
| 已接收 / 待映射 | — | — | 不回传 |
| 已接单 / 拒单 | — | — | 接单确认（SLA 从这一刻起算）；拒单或改期带原因代码 |
| 可派工 | released | open | — |
| 执行中 | accepted / in_progress | in_progress（可暂停） | 「开始」 |
| 完成 | completed | done | 结果事件 |
| 异常 | exception | 加备注保持 in_progress 或暂停 | 异常事件（原因代码） |
| 取消 | 只有管理员能取消 | cancelled | 取消确认 |
| 回传：待同步 → 已同步 / 失败 / 死信 | Outbox（要做成多目标） | 有争议的行不开票（3.8） | — |

**接单这一步**：工单在「已接收」之后，先判断在不在合同范围内、产能够不够。在范围内、产能够的才接单，接单确认回传仓库方，SLA 从接单时刻起算。超出工作包约定的日 / 周产能，或资料不全的，带原因代码拒单或改期。每张接下的工单，就是框架合同下的一次单项委托（Einzelabruf）。

### 3.4 映射到工作包和 SOP 版本

- 每个连接器配一张**映射表**：（仓库方单据类型 + 货主 + 作业类型）→（工作包、作业代码、SOP）。映射表在 HR 里维护，因为工作包在 HR，然后以快照同步给 WMS（经 P0-8 的下发通道，现在还没有）。
- 匹配不上的工单进「待映射」池：**不派工，也不开票**，在异常中心报警，由驻仓经理处理。
- SOP 版本在派工那一刻冻结在工单上（SOP 修订 ID，附代码 + 版本 + 内容哈希）。之后每个完成事件、SLA 月报和作业 / 验收记录（Leistungsnachweis）里都带这个版本。将来有质量争议或调价，都能追到当时用的是哪条规则。**前提是 SOP 版本不能被悄悄改掉**：现有 `update_sop`（`backend/routers/personnel.py:1829`）直接覆盖内容，`version` 是手填文字（默认 1.0），不自动递增，没有历史版本也没有哈希，所以要先做 P0-5 的不可修改修订表。
- 价格只认一个来源：`WorkPackageRate`（按 `operation_code` 分版本）。现在的问题比「两套价」更大：`build_invoice_lines`（`backend/routers/finance.py:1125` 起）有三种价格来源，都不按工作包分：工时行用 `Warehouse.rate_hourly`，按仓库汇总，行文字固定为「Personaldienstleistung Lager」；柜行用仓库柜价或 `ContainerRecord.client_revenue`；作业行用 `OperationType.client_rate`。按小时计费的维修（REP_LABOR）会落进工时行，承揽和服务合同的账单上就会出现「Personaldienstleistung」字样，这是派遣的迹象。也没有 15 分钟计费规则。改法见 P0-7。

### 3.5 派工：在主系统里做

派工权限照旧：调度角色才能派；组长只能派自己的工作包（`backend/routers/work_jobs.py`）。派工时依次检查下面几项，前两项已有，后面的要新做。

| # | 检查 | 现状 | 不通过时 |
|---|---|---|---|
| 1 | 工人分配在这个现场 | 已有 | 拒绝 |
| 2 | 工人在这个工作包上有有效的入场安排（WorkAssignment），派遣人员和承揽人员不混用 | 已有（`_require_placed`） | 拒绝 |
| 3 | 有所需技能，等级够，证书在有效期内 | **没有**：`Employee.skills` 是 200 字符的自由文本；作业任务派工（`backend/routers/work_jobs.py`）完全不看技能；`backend/routers/dispatch.py` 里的子串匹配只用于招聘时给人才库候选人加分 | 拒绝；30 天内到期的只提醒 |
| 4 | 已确认冻结的那一版 SOP | **没有**：SopAck 已经按版本记录了，但派工时不查 | 拒绝，或在 PDA 上先确认再开工 |
| 5 | 需要监督的等级（在训）现场有带教人 | **没有** | 拒绝 |
| 6 | 法定禁止项：未成年人和孕期、哺乳期员工不做计件或规定节奏的作业 | **只有档案层面的提醒**（`backend/services/ausbildung.py`：未成年人的结算方式是计件时提示）和「学徒不能派遣」的拒绝；派工时没有按作业类型拦截，MuSchG 没有检查。新做：作业类型加「计件 / 规定节奏」标记，派工时对未成年人和已登记的孕期、哺乳期员工拒绝 | 拒绝 |

**合同模式规则**（硬规则）：工作包的 `delivery_model` 是 `werkvertrag` 或 `dienstvertrag` 时，仓库方工单里带的任何指定人（assignee）字段一律忽略并记日志，只有我们的调度员能派人。`aueg`（Rental 579）工作包才允许接受客户指定的人。这条规则和上表都只在 HR 生效；WMS 侧（接任务、扫码、退货鉴定）现在没有门禁，见 P0-4 的「WMS 侧门禁」。

**粒度**：HR 管到作业任务（WorkJob）和派给谁这一层。具体到哪一件、哪个工位，由 WMS 的任务队列在已派的人之间分配。工人只能在自己被派到的作业里、在自己的资质范围内自取下一件。

### 3.6 执行：在 WMS 里做

- **开工**：扫工牌，WMS 用资质快照再校验一次。快照只有工号、技能代码、等级、有效期，加上允许的工作包代码和 `delivery_model`。快照经 P0-8 的下发通道送来；超过 N 小时没拿到最新快照，WMS 停止接需要资质的任务。
- **按步骤做**：PDA 或工位屏显示 SOP 步骤和检查项；关键检查项要扫码或勾选才能进下一步。现在 SOP 步骤里的 `check` 和 `evidence` 只是文字（`backend/models/personnel.py`），PDA 不强制。
- **必拍证据**：沿用 `wms/ext/photos.py` 的 `attach_photos`，服务端强制每一步必须拍的照片类型。这个机制已经用在收柜、空柜、装车、计划外货物上，要给退货和维修新增照片类型（见姊妹篇）。
- **计时**：每个任务记开始、暂停、完成，算出人工分钟数。这是维修按工时计费和计算标准工时的依据。
- **指令留痕**：谁在什么时候给了什么指令都记日志。仓库方的投诉以缺陷通知的形式进入我们组长的待办，不直接到工人。
- **证据怎么存、怎么给仓库方**：原件存在我们这边；给仓库方的是 SHA-256 哈希加一个会过期的链接，另做一个重新签发链接的接口。S3 一类的预签名链接最长 7 天（[AWS](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html)）。照片上的面单和地址要打码。只有仓库方有附件接口时，才直接上传给他。
- **现状**：WMS 现在把照片（≤ 2 MB）和视频（≤ 500 MB，分块）存在数据库里（`wms/ext/photos.py`、`wms/ext/models.py` 的 Photo 表），没有对象存储，所以「会过期的链接」要自己做：WMS 签发带有效期的 HMAC 令牌下载链接，并记录每次下载。面单和地址打码要新做。逐件照片和视频量大以后数据库会膨胀，P2 之前评估是否迁到对象存储。

### 3.7 回传：WMS → 仓库方

| 事件 | 回传内容 | 粒度 | 时效（建议默认） | 失败时是否阻塞 |
|---|---|---|---|---|
| 接单 / 拒单 | 接单确认；拒单或改期的原因代码 | 单 | 收到工单后 ≤ 15 分钟 | 不阻塞；看板标红 |
| 收货确认 | ASN 行实收、破损、差异、批次 / 效期 | 行 | ≤ 15 分钟 | PDA 提示，由驻仓经理决定是否暂停下一步 |
| 上架 / 移库 | SKU、批次、数量、源库位 → 目标库位 | 行 | ≤ 15 分钟 | 同上（模式 B 下不及时写回，仓库方会按过期库存分配订单） |
| 拣货 / 打包 / 发运 | 实拣数、缺拣及原因、包裹、运单号、重量 | 行 / 包裹 | ≤ 15 分钟 | 同上 |
| 盘点 | 作为「差异建议」提交仓库方审核，不直接改他的账（对应现有的盘点差异审核池 `FlowPool`） | 库位 × SKU | 盘点结束当天 | 不阻塞 |
| 退货 | 已收到；鉴定结果（等级、处置）；完成 | **需要时逐件**：序列号、等级、处置、照片链接 | 鉴定结果 ≤ 1 个工作日（受平台退款时限约束，见姊妹篇 2.3） | 不阻塞，但看板标红 |
| 维修 | 诊断结果、故障代码、维修动作、更换的备件、测试结果、最终等级 | 逐件；仓库方系统没有对应字段的，写进自定义字段或附件，同时放进我们的客户门户和 SLA 月报 | 当天 | 不阻塞；看板标红 |
| 任务状态 | 开始、完成、异常（原因代码） | 只带班组、工位或假名，**不带个人** | ≤ 15 分钟 | 不阻塞 |
| 取消确认 | 已取消；如有已完成部分，附上 | 单 | ≤ 15 分钟 | 不阻塞 |

时效数值是建议默认值，按客户要求填，写进接口附件（8.3）和 SLA。看板显示「超时待回传」。

**机制**

- **事务型出站队列**：业务变更和事件写在同一个数据库事务里，再由转发程序发出去（[transactional outbox](https://microservices.io/patterns/data/transactional-outbox.html)）。这样保证「至少送达一次」，接收方必须自己去重。同一张单的事件带序列号，保证顺序。
- **幂等键**：每条回传都带幂等键，参考 [IETF Idempotency-Key 草案](https://datatracker.ietf.org/doc/html/draft-ietf-httpapi-idempotency-key-header)（还只是草案，不是正式 RFC）。JTL 的写接口也接受客户端生成的去重键。
- **签名**：现有 webhook 用 `X-Segen-Signature`，是对 timestamp.body 做 HMAC-SHA256（`wms/ext/openapi.py`），能用但不是通用标准。建议再加上 Standard Webhooks 的 `webhook-id` / `webhook-timestamp` / `webhook-signature` 三个头，伙伴可以直接用现成的库校验（[说明](https://developer.skovik.com/docs/api-webhooks-receiving)）。
- **确认、重试、死信**：仓库方确认收到才标「已同步」。失败按退避重试；超过上限进死信，在异常中心报警，在看板上显示「回传失败」。
- **不可逆的回写要先放行**：有些平台的接受是最终的。比如 OTTO Market 退货一旦接受，可能马上触发给终端客户退款（[OTTO returns](https://api.otto.market/docs/functional-interfaces/returns)）。这类回写必须先经过「最终放行」这一步，由有放行资格的人点确认，再进出站队列。

### 3.8 对账

- **每天**，按工作包、按连接器出一张表，列五个数：收到的单、派出的任务、完成的任务、仓库方确认的回传、开票的行；另外列回传失败和死信的数量。在我们承包的范围内，再按 SKU / 批次 / 库位比对库存快照的偏差（`OUTSOURCED_OPERATIONS.md` 第 5 节）。
- **有争议的行不开票**。没被确认的回传分三种情况处理：
  1. **回传失败（技术原因）**：行进入「待回传」。对账表能证明作业已完成的，照常开票；补齐回传后，在账单附件里补上确认号。
  2. **仓库方拒收或提出具体缺陷**：该行冻结，走缺陷通知流程。
  3. **我方发出完成通知后 X 个工作日内，仓库方没有提出具体缺陷的**：视为验收（§ 640 Abs. 2 BGB，合同里写明期限和提示），照常开票。
  这样仓库方不能靠不发确认（不管是技术故障还是故意）拖住我们的收款。需确认：Rechtsanwalt（视为验收条款的写法和期限）。
- 实时看板（`wms/ext/livework.py`）上加四种状态：待回传、超时待回传、回传失败、对账差异。
- 仓库方自己的人在我们承包的库位上做了作业：记为「外部调整」，并在异常中心提示。

---

## 四、功能分工表：公司主系统 vs WMS

原则：**人、钱、合法性归 HR；货、作业、证据归 WMS**。HR 只拿作业代码、数量、工号或假名；设备和终端客户数据留在 WMS（白名单规则见 `wms/EU_CROSS_BORDER_OPERATING_MODEL.md`）。

| 功能 | 主账在哪 | 另一边有什么 | 为什么这样分 |
|---|---|---|---|
| 客户（合同方 = 委托方，可能是仓库方，也可能是卖家，见 8.4） | **HR**（客户、`CustomerContract`；要新增：工作包上分开记「委托方（货主）」和「系统运营方（仓库方）」） | WMS 只有本仓的货主代码（`client_code`）和映射 | 合同、开票、催款都在 HR；WMS 用货主代码划范围、做逐件记录 |
| 合同（哪家公司签、派遣还是承揽） | **HR**（`entity_id`、`delivery_model`） | WMS 只收到工作包上的模式标志，派工时用 | 决定能不能把人派给客户指挥，这是整个集团结构的生命线（`docs/集团结构优化方案.md`） |
| 工作包 | **HR**（`WorkPackage`：范围、SLA 目标、保底量、取消费、采集方式 `capture_profile`） | WMS 收快照（经 P0-8 下发通道，现在还没有）：代码、作业类型、`delivery_model`、证据规则、SLA 时限 | 价格、SLA 和「谁能在这干活」都挂在工作包上 |
| 价格（应收 / 应付） | **HR**（`WorkPackageRate`，按版本） | 模式 B 下 WMS 不定价，只发作业代码和数量 | 价格只有一个来源，避免两套价 |
| WMS 计费代码 | **WMS**（`FEE_CODES`，只在模式 A 向货主收费时用） | HR 维护计费代码和作业代码的对照 | 模式 A 是 WMS 向货主收费；模式 B 是 HR 向仓库方开票 |
| SOP 库（版本、步骤、签核、确认） | **HR**（`SopDocument` / `SopAck`） | WMS 显示冻结的版本，强制执行其中的检查项和证据 | SOP 既是培训文件也是合规文件，按人按版本确认；WMS 负责执行 |
| 技能 / 资质 / 证书 | **HR**（主数据：有效期、证书文件、评估记录） | WMS 只有精简快照（经 P0-8 下发）：工号、技能代码、等级、有效期、允许的工作包和 `delivery_model` | 这是人事数据，受 DSGVO 保护；证书文件和健康数据不出 HR |
| 派工（派给谁） | **HR**（`WorkJob` 成员、现场派工 `/site-dispatch`） | WMS 收派工名单快照，在已派的人之间分配具体件和工位，并在接任务、扫码、鉴定、放行时按名单校验（P0-4） | 派遣 / 承揽隔离和资质检查的规则只在 HR 定；WMS 只按快照执行，不另定规则 |
| 工时 / 计件 | **HR**（`WorkSession`、`OperationLog`、三方核验） | WMS 的扫码事件经出站队列送到 HR | 最低工资法要求的工时记录和工资计算都在 HR |
| 工资 | **HR** | — | — |
| 开票（给委托方） | **HR**（只用已核验的行；有争议的行冻结，规则见 3.8） | 模式 A 自营仓：WMS 向货主收仓储和操作费；CDW 车间的维修和测试仍由 HR 开票 | 我们的账单和仓库方系统里的一致；开票主体、编号、DATEV 只在 HR |
| SLA 月报 | **HR**（`backend/services/sla_report.py`） | WMS 每天推 KPI（`wms/ext/hrkpis.py`），要补退货和维修 KPI | 月报是对客户的正式文件（Leistungsnachweis） |
| 库存 | 模式 A：**WMS**；模式 B：**仓库方 WMS** | 模式 B 下我们只记执行账，每天对账；HR 永远不碰库存 | 一个库存只能有一个主账 |
| 任务 | **WMS**（`WorkTask`、退货单、增值单） | HR 只看作业任务这一层的汇总 | 执行细节留在执行系统 |
| 工位 / 设备（测试台、ESD 工位、测试仪及其校准到期日） | **WMS**（要新做工位主数据） | HR 管谁有资格用 | 校准和工位状态是执行的前提，人员资格是人事的事 |
| 证据（照片、视频、测试记录、擦除证书） | **WMS** | HR 只有数量 | 证据里有 SKU、序列号和终端客户信息，按白名单不进 HR |
| 连接器 / 外部系统 / ID 映射 / 游标 | **WMS**（每仓一套） | HR 只有我们自己 WMS 的推送密钥（`IngestSource`） | 集成属于执行侧，一个现场一个地方管 |
| KPI | WMS 按天、按货主算作业 KPI；**HR** 汇总成 SLA 和个人 KPI | 个人 KPI 只在 HR，严格限制谁能看 | 员工数据保护（见姊妹篇第五节） |
| 异常 | **WMS** 异常中心 | HR 工单 / 质量事件（现在靠手工链接 `toHrTicket` 转过去） | 异常出在现场，处理结果要进人事和质量记录 |
| 终端客户数据（姓名、地址、买家留言） | **只在 WMS**，尽量少存 | 永远不进 HR | 数据最小化，AVV 范围清楚 |

---

## 五、连接器目录：先接哪些

先做的一步不需要写代码：**运营经理逐个客户问清楚，他们实际在用什么系统，能不能给后台接口文档和沙箱**（需确认：各客户）。下表的优先级在拿到答案后再调整。

| 系统 | 对我们意味着什么 | 已知能拿到什么 | 怎么接 | 难度 | 建议优先级 |
|---|---|---|---|---|---|
| **文件通道**（CSV / XLSX，走 SFTP 或邮件） | 所有仓库方都能用 | 仓库方导出什么就是什么 | 每家一份列模板，复用 `BULK_MODULES` | S | **P0** |
| **领星 WMS**（xlwms） | 仓库方用的海外仓 WMS。有两套接口：给货主的 OMS 接口，和给仓库方自己的后台（「服务商」）接口。我们要的是后者 | 后台接口文档 [apidoc-omp.xlwms.com](https://apidoc-omp.xlwms.com/reference)（标题是「服务商内部系统对接文档」）。请求带 appKey、sign、reqTime；小包出库每次最多 100 单（[OMS 文档](https://apidoc-oms.xlwms.com/reference/createoutboundorderusingpost)）。退件先在 OMS 建单，再在 WMS 清点收货。WMS 回调签名的说法只来自一个非官方 SDK。**没找到**按任务、按作业员的接口。帮助中心说后台 API 信息只用于智能设备对接，不能拿来授权 ERP（[帮助中心](https://help.xlwms.com/d458/aabc/b26d/9125)）。市场份额约 33 % 的说法来自转载的营销材料，可信度低 | 拉取 + 回写，具体看后台接口能给到哪一层 | M | **P1**（客户在用的话） |
| **易仓 WMS / OMS** | 主流海外仓 WMS 之一 | 第三方资料一致指向统一网关 `openapi-web.eccang.com/openApi/api/unity`，参数有 app_key、service_id、interface_method、biz_content，MD5 签名（[资料](https://www.qeasy.cloud/a/12835)）。签名细节未经官方确认。一份 Apifox「WMS-API」文档有入库单、退货单、出库单、B2B 几组接口，但不能确认是易仓官方的。没找到公开 webhook | 拉取 + 回写 | M | **P1**（客户在用的话） |
| **我们自己的海外仓式开放 API** | 积加、店小秘等 ERP 习惯调用海外仓的接口，在第三方海外仓 API 里只看到它们作为平台代码出现（[例](https://4exfzx8zx5.apifox.cn/api-188783342)）。我们提供一套写清楚文档的接口，它们就能把单推给我们 | 现有 `/openapi/v1`：商品、入库单、订单、库存、退货、webhook，按货主发 Key（`wms/ext/openapi.py`） | 加作业单 / 任务 / 退货状态和逐件结果接口；加**仓库方级别**的 Key 和事件 | M | **P1** |
| 马帮 | ERP / WMS | 申请后发 AppKey，按开发者账号授权接口权限。800+ 和 1579+ 两个连接仓数都是营销说法，而且互相对不上（[资料](https://www.explinks.com/api/scd202403223690217399f0)） | 拉取；HR 已有马帮报表的列名预设（`SYSTEM_PRESETS`），C 模式可以直接用 | M | P2 |
| JTL-Wawi / JTL-FFN | 德国卖家常用。FFN 在卖家的 Wawi 和服务商的 WMS 之间转发 | 服务商一侧有出库、入库、退货，以及变更流（第三方 PHP 客户端，可能过时）。退货状态有 Announced、Arrived、Completed（[JTL 退货](https://guide.jtl-software.com/en/jtl-fulfilment-network/fulfilment-service-providers-with-jtl-wawi/managing-returns/)）。Wawi REST 有退货接口，写接口可带去重键（[JTL API](https://developer.jtl-software.com/products/erpapi/openapi/appregistration)） | 服务商侧 FFN 适配器 | M | P2（有德国卖家客户时） |
| 通途 Tongtool | ERP | app_token 加 MD5 签名；每分钟 5 次的说法只来自社区 SDK（[SDK](https://github.com/hiscaler/tongtool)） | 拉取 | M | P3 |
| 万邑通 Winit | 海外仓（面向卖家的 OMS 接口） | 官方：两种 MD5 签名，默认每分钟 1000 次（[官方](https://developer.winit.com.cn/document/detail/id/93.html)）。入库 V1 接口已停用 | 只有仓库方本身是万邑通体系时才有意义 | M | P3 |
| 谷仓 Goodcang | 海外仓 OMS | app-token / app-key 放在请求头（[官方](https://oms.goodcang.com/default/open/api-call)）。没找到退件接口和 webhook，要问客户经理 | — | M | P3 |
| 4PX | 海外仓 | 注册账号、建应用、审核通过后发 AppKey / Secret；退货要另外申请 GRS 品牌（[4PX](https://open.eu.4px.com/)）。签名算法和限流不明 | — | 不明 | P3 |
| Xentral | 德国中小企业 ERP | v3 API 用个人访问令牌（可设权限范围），每分钟 100 次，有退货接口；webhook 在测试阶段，要找 Xentral 申请开通（[Xentral](https://developer.xentral.com/reference/rate-limiting)） | 拉取 | M | P3 |
| plentymarkets / PlentyONE | 德国电商 ERP | REST 只在 Expand 及以上套餐开放；每用户每分钟读 200 次、写 80 次（[官方](https://developers.plentymarkets.com/en-gb/developers/main/rest-api-guides/getting-started.html)）。没有通用 webhook | 按更新时间增量拉取，或做插件 | M | P3 |
| Billbee / Afterbuy | 德国电商工具 | Billbee 约每秒 2 次（第三方资料）；Afterbuy 是 XML API，集成方一般按小时同步 | 拉取 | M | P3 |
| SAP S/4HANA / Business One | 大客户 | S/4 用 IDoc（入库 / 出库交货单）或 OData；B1 用 Service Layer（[SAP PRESS](https://blog.sap-press.com/integration-options-and-process-flows-for-3pl-with-warehouse-management-systems-in-sap)）。一般要通过客户的 SAP 合作伙伴或中间件接 | 按需 | L | 按需 |
| MS Dynamics 365 Business Central | 中型客户 | API v2.0 用 OAuth；webhook 订阅 3 天过期要续订，BC 会重试 36 小时（[微软](https://learn.microsoft.com/en-us/dynamics365/business-central/dev-itpro/api-reference/v2.0/dynamics-subscriptions)）。退货单能不能订阅 webhook 未确认 | 按需 | M | 按需 |
| EDI（EANCOM） | 大零售商 | DESADV / RECADV / INVRPT | 按需 | L | 按需 |
| 平台：Amazon SP-API | 平台数据，**我们不是卖家** | FBA 退货报表带每件唯一的 license-plate-number；移除单报表可以当退货到仓的预报（ASN）用（[Amazon](https://developer-docs.amazon.com/sp-api/docs/fba-removals-reports-attributes)）。通知只走 SQS 标准队列，不保证顺序，会有重复 | 要卖家授权应用。通常通过仓库方或卖家的 ERP 拿数据更简单 | M | P3 |
| 平台：OTTO Market | 退货结果的回写目标 | 退货接受 / 拒收接口带原因和商品状态；**接受是最终的**，可能立即触发退款（[OTTO](https://api.otto.market/docs/functional-interfaces/returns)） | 回写前必须先放行（见 3.7） | M | P3 |
| 平台：TEMU / SHEIN / Kaufland | 退货数据 | 只有第三方或要申请才能看的资料；Kaufland 的文档要申请访问（[Kaufland](https://www.kauflandglobalmarketplace.com/kaufland-seller-api-en/)） | 通过卖家 ERP | 不明 | 按需 |

注意：HR 里现有的 `SYSTEM_PRESETS`（generic、mabang、lingxing、eccang、ybkpi、container_app）只是**作业报表导入时的列名别名**，用来回答「谁做了什么、做了多少」。它们不是接口连接器：不能从这些系统拉工单，也不能把结果写回去（`backend/services/ops_ingest.py:1-103`）。

---

## 六、仓库里已经有什么、还缺什么

### 6.1 已有（可以直接复用）

| 部件 | 位置 | 对作业中枢有什么用 |
|---|---|---|
| 作业指令批量导入模板（退货、销毁、售后理赔、入库、上架、盘点、拣货、出库），预览 → 提交 → 错误行 CSV | `wms/main.py:508-552`、`1394-1730` | 文件通道的基础；目前只生成指令，不动库存，也不回传。**不能直接给仓库方用**：公共列 `assigned_employee_no` 会原样写进 `WorkTask`，等于仓库方能点名派人（见 P0-2） |
| ERP 任务接口 `POST /api/v1/integrations/erp/tasks`，按 external_ref 幂等 | `wms/main.py:1731-1813` | 能接任务。但它用的是 HR 对接码里的推送密钥，所以只适合**我们自己的** HR / ERP，不能给仓库方用 |
| 开放 API + webhook：按货主发 Key、只存 SHA-256、HMAC 签名、防 SSRF、重试 1 分钟到 24 小时、16 种事件 | `wms/ext/openapi.py` | 海外仓式 API 的基础；回传通道的雏形 |
| 出站队列（推给 HR，带退避重试） | `wms/main.py:1073-1105` | 要扩展成多目标 |
| 渠道同步去重（tenant + connector + idempotency_key 唯一） | `wms/main.py`（`ChannelSyncEvent`） | 下行去重 |
| 平台 / 物流商适配器的统一写法 | `wms/ext/platforms.py`、`wms/ext/carriers.py` | 仓库方适配器照这个写 |
| 盘点差异审核池 | `wms/main.py`（`FlowPool`） | 盘点结果作为差异建议回传 |
| 服务端强制必拍照片 | `wms/ext/photos.py` | 证据规则 |
| 退货：RMA、无主件、A–D 等级、四种处置、`return.completed` 事件 | `wms/ext/returns.py` | 退货专项的基础（姊妹篇） |
| 增值服务（换标、组套、拆套、拍照、质检、重新包装），换标防错 | `wms/ext/vas.py` | 维修 / 测试类服务的基础 |
| 实时作业看板，退货默认时限 1440 分钟、增值 480 分钟 | `wms/ext/livework.py:24-40` | 加回传状态 |
| HR：工作包 + 分版本价格 | `backend/models/domain.py:98-333` | 价格和 SLA |
| HR：作业任务、派工、`_require_placed` | `backend/routers/work_jobs.py` | 派工和派遣 / 承揽隔离（只在 HR 生效，WMS 侧见 6.2 #3） |
| HR：作业任务接口 `/api/v1/work-jobs/ingest`（每次最多 500 条，按 external_ref 更新或新建） | `backend/routers/work_jobs.py:563-651` | WMS 推作业任务到 HR |
| HR：外部数据源（权限范围、字段映射、作业员映射） | `backend/services/ops_ingest.py`、`backend/routers/external.py` | C 模式导入报表 |
| HR：采集方式 / 对客户报表方式（按仓库、按工作包，有版本） | `backend/services/warehouse_profiles.py` | 声明某个工作包的结果从仓库方 WMS 来、哪些字段回给客户 |
| HR：SOP（步骤、检查项、证据、按版本确认） | `backend/models/personnel.py:215-258` | SOP 库 |
| HR：培训记录、入场前准备检查 | `backend/services/hr_readiness.py` | 资质门禁的雏形 |
| HR：SLA 月报 | `backend/services/sla_report.py` | 对客户报告 |
| HR ↔ WMS 对接码和单点登录 | `backend/models/wms_link.py` | 每仓一套的接线方式 |

### 6.2 还缺（按影响排序）

| # | 缺什么 | 影响 | 在哪做 |
|---|---|---|---|
| 1 | 外部系统登记、ID 映射、拉取游标、代运营合同、承包范围规则：`OUTSOURCED_OPERATIONS.md` 第 8 节规划过，代码里一个都没有 | 不能接仓库方系统 | WMS |
| 2 | **HR → WMS 没有下行通道**，现在只有 SSO 吊销调用（`backend/services/wms_sso.py`）。工作包快照、映射表、资质快照、派工名单都依赖它 | 本文的分工落不了地：WMS 拿不到「谁能做什么」 | HR + WMS（P0-8） |
| 3 | WMS 侧没有工作包和合同模式门禁：`/api/v1/tasks/{id}/transition` 允许该实例任何 worker 账号接未指派的任务；`/api/v1/scans` 和退货鉴定（`wms/ext/returns.py` inspect_return）也不检查 | 派遣员工可以在 PDA 上直接做承揽工作包的活，派遣 / 承揽隔离被绕过 | WMS（P0-4） |
| 4 | 出站队列只有一个目标（HR）；没有按目标的确认和死信 | 不能可靠回传 | WMS |
| 5 | webhook 只能按货主订阅：`emit()` 遇到空的 client_code 直接返回 0，所以没有仓库方级别的事件；也没有增值、任务、退货逐行鉴定、维修这几类事件 | 仓库方收不到他要的事件 | WMS `wms/ext/openapi.py` |
| 6 | 开放 API 没有作业单、任务、退货状态查询、增值的接口，消息也没有版本号 / 序列号 | 海外仓式 API 不完整 | WMS |
| 7 | `WorkTask` 只记状态和备注，不记结果数量、等级、证据，也不回调发起方；PDA 任务页只有状态按钮加备注 | 结果回不去 | WMS `wms/main.py`、`wms/static/pda.html` |
| 8 | CSV 模板的公共列 `assigned_employee_no` 原样写进 `WorkTask`；worker 只能看到指派给自己或未指派的任务 | 仓库方能通过文件点名派人，和 3.5 的硬规则冲突 | WMS `wms/main.py`（P0-2） |
| 9 | HR 作业任务接口的任务数据里没有工作包代码、作业代码、SOP 修订、所需技能；HR 从不向来源回报。（来源写死 `wms` 不是问题：仓库方系统只接到该仓 WMS，HR 永远只从我们自己的 WMS 收作业任务，external_ref 已经带 `wms:{仓}:` 前缀，不会串号。**不允许仓库方直连 HR**） | 派工拿不到 SOP 和技能 | HR `backend/routers/work_jobs.py` |
| 10 | 退货单、增值单、上架、`WorkTask` 都不会推到 HR 变成作业任务（`wms/ext/hrjobs.py` 只推入库、快拆柜、拣货波次）；不动库存的增值服务和「销毁」处置连作业流水都不生成 | 这些活在派工和工资里看不见 | WMS `wms/ext/hrjobs.py`、`wms/ext/common.py` |
| 11 | 换标和组套会同时写出库（−）和入库（+）两条流水，出站队列取绝对值；HR 匹配时把 'label' 关键字归到 LABEL，所以换标件可能被**算两次**，组套事件则匹配不上。这一点还没验证 | 计件工资可能多算 | 需确认：IT 写一个测试（`backend/services/ops_ingest.py:312-328`） |
| 12 | WMS 推过来的作业代码（`WMS_RECEIVE` / `WMS_UNLOAD` / `WMS_TRANSLOAD` / `WMS_PICK`）在 HR 没有预置为作业类型 | 管理员不手工建，推来的任务就没有作业类型 | HR `backend/seed/init_data.py` |
| 13 | 没有技能目录，派工不卡资质 | 不合格的人也能被派去干有资质要求的活 | HR |
| 14 | SOP 没有挂到工作包 / 作业类型 / 任务；`update_sop` 直接覆盖，没有不可改的修订版本；派工时不查确认；PDA 不强制检查项 | 规范执行不了，冻结的版本号可以被悄悄改掉 | HR + WMS |
| 15 | 账单草稿有三种价格来源（仓库时薪、柜价、`OperationType.client_rate`），都不按工作包分，不用 `WorkPackageRate`；工时行文字固定为「Personaldienstleistung Lager」 | 两套价；承揽和服务合同的账单上出现派遣字样 | HR `backend/routers/finance.py`（P0-7） |
| 16 | 质量事件不从 WMS 异常自动生成；`QualityEvent.deduction` 挂在员工身上（见姊妹篇 5.5） | 质量数据不全，还有违法扣工资的风险 | HR |
| 17 | 工作包上只有一个 `external_project_key` 字段，没有集成端点、所需技能、SOP 版本；只有一个 customer，分不出委托方（货主）和系统运营方（仓库方） | 映射没有地方配；三方关系记不下（8.4） | HR |
| 18 | 没有对账报表，看板上没有「待回传 / 超时待回传 / 回传失败 / 对账差异」 | 账对不上时发现不了 | WMS + HR |
| 19 | 没有 WMS 侧的邮件收件通道；派活邮件发到 HR 部门邮箱的话，附件会存成 HR 的 FileBlob | 邮件派活要人工转一次；SKU 和客户数据进 HR，违反白名单 | WMS |
| 20 | WMS 没有对象存储：照片和视频存在数据库里；没有带有效期的下载链接；面单打码不存在 | 证据给不了仓库方；量大后数据库膨胀 | WMS `wms/ext/photos.py`、`wms/ext/models.py` |

---

## 七、分阶段路线 P0–P3

工作量：**S** = 一个模块内的改动；**M** = 跨几个模块，要准备测试数据；**L** = 新的子系统，或者依赖外部方配合。本文不估人天。
**负责人和日期**：「内部负责人」写角色（总经理 / CDW 负责人 / 运营总监 / 驻仓经理 / HR / IT 负责人 / 财务）。「目标日期」由总经理在启动会上填具体日期；括号里是建议的里程碑顺序。

### P0 打地基（不依赖任何仓库方接口）

| 交付物 | 内容 | 量 | 内部负责人 | 目标日期 |
|---|---|---|---|---|
| P0-1 标准工单 + 外部系统登记 | WMS：`ExternalSystem`、`ExternalIdMap`、`SyncCursor`，最简版的 `OpsContract` / `ScopeRule`；状态口径按 3.3 节（含接单 / 拒单） | M | IT 负责人 | ____（第一次文件试导入前） |
| P0-2 文件通道 | `BULK_MODULES` 改为输出标准工单；每家客户一份列模板；SFTP 目录或上传入口；WMS 侧的邮件收件通道；错误行 CSV。**现有 CSV 模板的 `assigned_employee_no` 列会直接写进 WorkTask，等于仓库方可以点名派人。承揽和服务合同工作包：导入时这一列一律忽略并记日志，给仓库方的模板里删掉这一列；只有 aueg 工作包保留** | S–M | IT 负责人；列模板由驻仓经理向仓库方收集 | ____（第一次文件试导入前） |
| P0-3 HR 作业载荷 | `/work-jobs/ingest` 的作业载荷加上工作包代码、作业代码、SOP 修订 ID、所需技能。WMS 转发仓库方工单时，external_ref 用 `wms:{仓}:ext:{系统}:{单号}`。不允许仓库方直连 HR | S–M | IT 负责人 | ____（与 P0-1 同批） |
| P0-4 资质门禁 | **HR**：技能目录、员工技能（等级、有效期、评估人）、作业类型要求；派工硬拦截，30 天内到期提醒。**WMS 侧门禁**：HR 每次派工或资质变更后，向该仓 WMS 下发「员工 → 允许的工作包代码 + `delivery_model` + 技能快照」（经 P0-8）；WMS 在接任务、开工扫工牌、扫码、鉴定、放行时校验，不在名单内的拒绝并记日志。**门禁上线前，同一个 WMS 实例里不同时安排派遣员工和承揽员工** | M | IT 负责人；技能目录和初始数据由 HR 负责 | ____（中枢接第一张仓库方工单之前，必须完成） |
| P0-5 SOP 修订表 + 挂工作包 | 新增不可修改的 SOP 修订表（版本号自动递增、内容哈希、发布人、发布时间、改版类别：小改 / 大改 / 安全）。已发布的版本只读，改动必须发新版本；工单上冻结的是修订表 ID。SOP 关联到工作包和作业类型。派工检查按「员工 → 用户」映射查 SopAck；没有系统账号的工人，改为纸面签字后由组长录入 | M | IT 负责人；SOP 内容由运营总监负责 | ____（第一批退货 SOP 发布前） |
| P0-6 补齐推送 | 退货、增值、`WorkTask` 推为 HR 作业任务；在 HR 预置 WMS 作业代码；写换标重复计数的测试 | S | IT 负责人 | ____ |
| P0-7 价格只用一个来源 | 账单按工作包出行，按 `WorkPackageRate`（operation_code + rate_basis + unit_code）定价，覆盖工时、柜、作业三类行。取不到工作包价格时才退回旧价，并给出警告。承揽和服务合同工作包的工时行，文字不得用「Personaldienstleistung」，改为「Reparatur-/Serviceleistung Auftrag Nr. …（Abrechnung im 15-Minuten-Takt）」，并附逐单明细（CDW 模板 § 3 (4)）。15 分钟取整规则写进 rate 配置 | M | IT 负责人 + 财务 | ____（第一张中枢账单前） |
| P0-8 HR → WMS 下发通道 | 用对接码里的 SSO 密钥做 HMAC 签名推送，或者 WMS 定时拉 HR 的只读接口；内容是工作包快照、映射表、资质快照、派工名单；每份快照带版本号。WMS 超过 N 小时没拿到最新快照，就停止接需要资质的任务，并在异常中心报警 | M | IT 负责人 | ____（P0-4 的前提，最先做） |

**风险**：仓库方 Excel 数据质量差；现场觉得资质门禁「卡人」，有抵触；范围越做越大。
**验收标准**
- 用某个仓库方的真实 Excel（脱敏）导入一批退货工单：HR 里出现作业任务，带工作包和 SOP 修订 ID。
- 同一个文件导入两次，不会多建一张单。
- 承揽工作包的 CSV 里带了 `assigned_employee_no`，导入后任务仍未指派，日志里有记录。
- 给没有资质、或资质已过期的工人派工，被拒绝，并显示原因。
- 派遣员工在 PDA 上接承揽工作包的任务被拒绝。
- HR 改了某人的资质，5 分钟内该仓 WMS 开工校验结果随之改变。
- 已发布的 SOP 版本改不了；改动只能发新版本，旧工单上冻结的修订 ID 和哈希不变。
- 换标重复计数的测试有结论，确认有问题的已修好。
- 同一个作业在账单草稿和工作包里是同一个价；承揽或服务合同的账单里没有「Personaldienstleistung」字样。

### P1 第一家仓库方接口 + 回传 + 对账

| 交付物 | 内容 | 量 | 内部负责人 | 目标日期 |
|---|---|---|---|---|
| P1-1 第一个接口适配器 | 按客户实际用的系统，选领星 WMS 或易仓 | M–L | IT 负责人；接口文档和沙箱由运营总监向客户要 | ____（拿到沙箱后） |
| P1-2 多目标出站队列 | 按目标确认、重试、死信；加 Standard Webhooks 的三个头 | M | IT 负责人 | ____ |
| P1-3 回传事件 | 接单 / 拒单、收货、上架、拣货、退货结果、任务状态，时效按 3.7；仓库方级别的 webhook 订阅 | M | IT 负责人 | ____ |
| P1-4 对账 | 每日对账表（五个数加库存偏差）；有争议的行冻结，其他按 3.8 的三种情况开票 | M | IT 负责人 + 财务 | ____（第一张中枢账单前） |
| P1-5 看板 | 待回传 / 超时待回传 / 回传失败 / 对账差异 | S | IT 负责人；日常处理由驻仓经理负责 | ____ |
| P1-6 仓库方级别的 Key | 每家仓库方、每个方向单独发 Key，按权限范围授权，可轮换 | S | IT 负责人 | ____ |
| P1-7 海外仓式 API | 作业单、任务、退货状态和逐件结果接口 | M | IT 负责人 | ____ |

**风险**：系统厂商不给后台接口或沙箱；限流太严；仓库方不允许我们写回（那就退回 C 模式，只导入报表）；签名算法拿不到官方说明。
**验收标准**
- 试运行期间，每日对账五个数要么完全对上，要么每个差异都有原因。
- 同一张单重复推送多次，不会重复建单。
- 仓库方接口中断再恢复后，回传按顺序补齐，一条不丢。
- 每一条已开票的行，都能找到仓库方的确认号、视为验收的记录（完成通知 + 期满无缺陷），或者对账表证明（待回传的行补齐后补确认号）。
- 回写里没有任何能识别我们个人员工的字段。

### P2 退货与维修逐件记录（详见姊妹篇第八节）

逐件记录（序列号 / IMEI、等级、处置、证据、测试、维修、备件、工时）；每个客户可以配自己的等级和处置规则；逐件回传；退货和维修 KPI 进 SLA 月报。量：**L**。内部负责人：IT 负责人 + CDW 负责人。目标日期：____（R1 退货分流上线后）。
**验收标准**：每周随机抽 20 件设备，100 % 能查出从收货到出库的全链条：收货时间、照片组、等级、操作人（假名）、SOP 修订 ID、结果、证据。仓库方系统里的结论和我们记录的一致。

### P3 扩展

JTL-FFN、Xentral、plentymarkets、SAP / EDI 按客户需要接；平台退货回写（OTTO 等，前提是有放行步骤）；马帮、通途接口；给 ERP 用的海外仓式接口文档对外发布。量：**L**（每个连接器单算 M）。内部负责人：IT 负责人；接哪家由运营总监按客户需要定。目标日期：按客户逐个定。
**验收标准**：新接一个系统，只需要新增一个适配器和一份映射表，核心代码不改。

---

## 八、数据保护和合同要点

### 8.1 数据保护

- **角色**：退货和维修里有终端客户数据：姓名、地址、买家留言、面单照片，设备里还可能有个人数据。按仓库方或卖家的指示处理这些数据，属于委托处理（Art. 28 DSGVO），所以要和**每家仓库方或卖家签 AVV**，内容包括指示、技术和组织措施（Art. 32）、分包处理方链条、配合数据主体请求和数据泄露处理（[巴伐利亚数据保护机构的委托处理指引](https://www.datenschutz-bayern.de/technik/orient/oh_auftragsverarbeitung.pdf)）。卖家是控制者、仓库方是处理者、我们是分包处理者，还是另有安排，要按实际关系定。需确认：Rechtsanwalt（数据保护）。
- **第三国传输**：仓库方或卖家的 ERP / WMS 服务器、或者看照片的员工在中国，就要有 Art. 44 ff. 的传输依据（例如标准合同条款）。在设计上就要避免：带个人数据的照片和画面不发给在中国的人员。需确认：Rechtsanwalt。
- **我们员工的数据**：回写给仓库方的只有班组、工位或假名，不给个人绩效。个人扫码日志属于「适合监控绩效的技术设施」，有 Betriebsrat 时要共同决定（§ 87 Abs. 1 Nr. 6 BetrVG，[说明](https://www.betriebsrat.de/betriebsratslexikon/br/technische-kontrolleinrichtungen)）；违规收集的数据可能不能当证据用。这样做也符合承揽合同的要求：仓库方不评价我们的个人。
- **证据**：链接会过期，照片上的面单要打码，原件留在我们这边（3.6 节）。
- **保存期**：见下表（负责人：HR + 数据保护顾问；写进处理活动记录；详见姊妹篇 5.6 节）。是否要做数据保护影响评估（DPIA）：需确认，Rechtsanwalt。

| 数据 | 保存到什么时候 |
|---|---|
| ① 原始扫码明细（带工号） | 工资结算月加异议期（按劳动合同的 Ausschlussfrist）结束后假名化 |
| ② 维修追溯（假名操作人、测试记录） | 维修保修期（CDW 模板 § 4）+ 2 年（§ 634a BGB） |
| ③ 产品责任相关的逐件记录和擦除证书 | 10 年（新 ProdHaftG / Richtlinie (EU) 2024/2853；潜伏性人身伤害的延长期需确认：Rechtsanwalt） |
| ④ 终端客户数据 | 按 AVV 约定，作业完成后 X 天删除 |

### 8.2 接口 Key 和最小权限

- **每家仓库方单独发 Key，每个方向单独发**（读工单、写结果），只给需要的权限范围，可轮换。我们这边只存哈希，现有开放 API 就是这么做的（`wms/ext/openapi.py`）。
- **仓库方给我们的凭证**按最小权限要：领星 ERP 的 AppID / AppSecret 能访问**整个公司的数据**，IP 白名单只能填 IP、不能填域名（[领星](https://apidoc.lingxing.com/)）。所以优先要子账号或范围最小的授权，用固定出口 IP。Xentral 要带权限范围、有有效期的令牌，不要不过期的旧式令牌（[Xentral PAT](https://help.xentral.com/hc/en-us/articles/22627542067740-Personal-Access-Tokens-PAT-in-Xentral-API-User-anlegen)）。
- 凭证加密存在该仓的 WMS 里（平台凭证现在已经加密存储），不进 HR，不进日志。
- 我们发 webhook 只发到公网 HTTPS，并做防 SSRF 检查（已有）。

### 8.3 合同：接口附件（Schnittstellenvereinbarung）写什么

| 条款 | 内容 |
|---|---|
| 数据流和格式 | 哪些单据下行，哪些事件回传，字段表，用哪个通道 |
| 谁是主账 | 库存和订单以仓库方系统为准；**已完成的作业以我们的执行记录为准**；有分歧的，在约定天数内按对账表处理（天数空着，由合同填写）。开票规则和 3.8 一致：只有仓库方拒收或提出具体缺陷的行冻结 |
| 视为验收的期限 | 我方发出完成通知后 X 个工作日内，仓库方没有提出具体缺陷的，视为验收（§ 640 Abs. 2 BGB）；完成通知里要提示这个后果。X 由合同填写。需确认：Rechtsanwalt |
| 回传时效 | 每类事件的回传时效（3.7 表），以及我方回传失败、仓库方接口停机时谁承担后果 |
| 可用性和变更 | 仓库方接口停机怎么办（退回文件通道）；接口变更要提前通知（可以参考 OTTO：宣布新版本后，旧版本再支持 6 个月）；改造费用谁出 |
| 数据质量 | 主数据错误（条码、箱规、货主代码）不算我们的缺陷；因此产生的返工另行计费（走变更单 `KUNDE_CHANGE_ORDER`） |
| 指挥权（承揽 / 服务合同） | 仓库方只下达结果要求，不对我们的员工下指令；投诉找我方负责人。条款要和现场做法一致（[BA 说明](https://www.arbeitsagentur.de/datei/merkblatt-abgrenzung-zwischen-arbeitnehmerueberlassung-einsatz-arbeitnehmern_ba029700.pdf)） |
| 取消 | 已完成的部分按正常单价全额计费；未完成部分按 § 648 BGB（约定报酬减去节省的费用），或约定固定的工单取消费。现有 `cancel_fee_pct` 只管预约取消，工单取消费要新增字段 |
| 接单和产能 | 工单要经我方接单才生效（3.3）；工作包约定的日 / 周产能；超出产能的拒单或改期；每张接下的工单是框架合同下的一次单项委托（Einzelabruf） |
| 数据保护 | AVV 作为附件；分包处理方清单；第三国传输 |
| 计费口径 | 有争议的行不开票；技术原因回传失败和视为验收的行照常开票（3.8） |

需确认：Rechtsanwalt 审合同条款；客户确认数据字段和通道。

### 8.4 三方关系：卖家、仓库方、我们

在海外仓里，委托退货和维修的往往是**卖家（货主 / 品牌）**，仓库方只是推送工单的系统运营方。签合同前，每个项目都要写清楚下面四件事：

1. **合同方**：卖家直接和 CDW / Yuan Bo 签，还是仓库方总包、再分包给我们。
2. **工单的授权**：仓库方推送的工单是否代表卖家下单，要有卖家的书面授权。
3. **谁签字**：销毁、报价批准、数据擦除标准、AVV 由委托方（一般是卖家）签字，不是仓库方。
4. **开票对象和价格来源**：发票开给谁，价格按哪份合同。

**HR 要加的数据项**：`WorkPackage` 现在只有一个 customer。要加「委托方（货主）」和「系统运营方（仓库方）」两个字段；销毁、报价这类审批人只能从委托方的联系人里选。需确认：Rechtsanwalt（合同链和 AVV 角色）。

---

## 九、需确认清单（找谁）

外部顾问的问题，「内部负责人」就是负责委托顾问、并在目标日期前拿到书面答复的人。目标日期由总经理在启动会上填。

| 问题 | 找谁 | 内部负责人 | 目标日期 |
|---|---|---|---|
| 每家客户实际用哪个 WMS / ERP，能不能给后台接口文档和沙箱，允不允许我们写回；回传时效要求 | 客户（运营经理逐个问） | 运营总监 | ____（P1 选适配器前） |
| 回传要逐件（序列号、等级、照片）还是按单汇总就行 | 客户 | 驻仓经理 | ____（P1 选适配器前） |
| 领星 WMS 后台接口有没有任务级、作业员级的数据；易仓签名算法；领星 ERP 限流 | 客户 / 系统厂商 | IT 负责人 | ____（P1-1 开工前） |
| 各现场的合同模式（承揽 / 派遣 / 服务），是否允许客户点名派人；C 模式签承揽的 5 条前提是否够 | Rechtsanwalt（Arbeitsrecht）、客户合同 | 总经理委托 | ____（任何 C 模式现场续签或新签前，书面答复） |
| 每个项目的合同链：卖家直接签还是仓库方总包；仓库方推单是否有卖家授权（8.4） | Rechtsanwalt；客户 | 总经理委托；客户侧由运营总监问 | ____（第一份中枢合同签署前） |
| AVV 里谁是控制者、谁是处理者；第三国传输；要不要做 DPIA；保存期表（8.1） | Rechtsanwalt（数据保护）、数据保护顾问 | HR 委托 | ____（第一批含终端客户数据的工单前，书面答复） |
| 我们公司或客户现场有没有 Betriebsrat | 运营 / HR | HR | ____ |
| 换标和组套会不会重复计件 | IT（写测试） | IT 负责人 | ____（P0-6 内） |
| 接口附件条款、视为验收（§ 640 Abs. 2 BGB）期限、工单取消（§ 648 BGB）和取消费条款 | Rechtsanwalt | 总经理委托 | ____（第一份接口附件签署前，书面答复） |
