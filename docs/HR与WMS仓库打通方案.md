# HR 与 WMS 仓库打通方案

> 状态：2026-11-03 改写。按老板已拍板的决定（1.4）和重复数据核查改过：**不建仓群**，甲方的仓只认甲方-仓库关联，片区就是仓库的 `zone`。阶段 1（第 3 节 a–g）的代码已经做完并有自动测试，实际改了哪些文件、哪些测试，以及还没做的事，都在 3.2 的状态表里；正式上线（部署共享 WMS、设密钥）还没做。阶段 2（第 4 节）的代码也已做完并有自动测试，状态表在 4.0；其中人员名单下发是一条新的员工数据流，开关默认关，处理活动记录和员工告知做完之前不打开（6.6）。阶段 3 还没开始。
> 读者：老板看第 1、2、3 节；IT 看第 3–6 节。
> 行号：文中的「文件:行号」都按提交 5fb5d53（本轮开工前）。
> 相关文档：`docs/WMS对接HR说明.md`（一键开通的操作步骤，和手工对接老实例的对接码）、`docs/WMS作业中枢与仓库方系统对接方案.md`（数据边界在第五、八节；价格模型在 P0-7 下面的「价格模型：合同价 + 工作包例外」）、`docs/组织任命与现场链条.md`。

## 1. 结论先说

### 1.1 你的思路哪里对

思路是对的，而且代码已经朝这个方向走了一大半。

1. **仓库的主数据只有一份，放在 HR。** HR 的仓库代码（`Warehouse.code`，`backend/models/warehouse.py:13`）已经是到处通用的连接键，约 30 处都按它记：工作包、驻场安排、现场作业、打卡、工时、结算。WMS 的 `Tenant.erp_warehouse_code`（`wms/main.py:89`）存的也是这个代码。
2. **一个甲方有哪几个仓，HR 已经存着；片区也有。缺的是三件小事。**
   - 甲方的仓 = 甲方-仓库关联 `CustomerWarehouseLink`（`backend/models/domain.py:34-50`），在「客户合同与工作包 › ① 甲方 × 仓库」里维护（`frontend/src/pages/DeliverySetup.jsx:615`）。工作包必须挂在一条关联上（复合外键，`domain.py:111-116`）。
   - 它是多对多：一个仓可以同时服务几家甲方（共用现场）。种子数据里 QA2 同时关联 TEST Amazon 和 TEST TEMU，QA3 同时关联 TEST TEMU 和 TEST Zalando（`backend/seed/init_data.py:661-663`）。所以不能给仓库加一个「属于哪个组」的单值字段。
   - 片区 = `Warehouse.zone`（`warehouse.py:15`，如鲁尔东）；公司线 = `Warehouse.biz_line`（`:22`）。
   - 按片区任命、按甲方任命，现在都能用（`backend/services/access.py:234-282`）。
   - 「关系网」页是用这张关联表现算出来画的图（`GET /api/v1/relationships/network`，`backend/routers/relationship_management.py:870-923`），自己不存任何东西。
   - 缺的三件：同一甲方内按片区分开任命（**甲方 ∩ 片区**）；每个仓的 WMS 模式 `wms_mode`；自营仓的识别。自营仓不用加字段，从现有数据就能推出来：没挂任何甲方的仓，或者模式是 `stock` 的仓。
3. **人和任务通过仓库对上。** 人：家仓，加上当天在这个仓的驻场安排（`employee_site_codes`，`backend/routers/clock.py:100-104`）。任务：`WorkJob.warehouse_code`。WMS 推上来的作业，落到接入源绑定的那个仓（`backend/routers/work_jobs.py:689`）。

真正没打通的有五处：
- **WMS 的仓不是从 HR 的仓库建出来的。** 开一个 WMS 仓要约 25 个手工步骤，slug、地址、对接码要在两个系统之间来回复制粘贴（见文末附表）。WMS 没有建仓的接口，只能用命令行 `wms/manage.py:23` 或启动时的环境变量（`wms/main.py:3398-3412`）。
- **人没有跟着仓库走。**
  - HR 的普通工人账号能进**任何一个** WMS。`access_for`（`backend/services/wms_sso.py:46-66`）对工人用的是 `site_warehouse_codes`，而工人不在 `WAREHOUSE_SCOPED_ROLES` 里（`access.py:75`），得到的是「不限」。测试 `backend/tests/test_wms_sso.py:55-56` 还把这当成正确行为在断言。
  - 实例没填仓库代码时，仓库过滤整个跳过（`wms_sso.py:57`），谁都能进。
  - WMS 里没有本仓的人员名单，工人第一次单点登录时才建出账号；驻场结束了，账号也不会停用。
- **计件记录会悄悄丢。** 只靠驻场安排进这个仓的人，在 WMS 的计件记录会被 HR 拒收，WMS 却当成已发送（3.d）。这一条是读代码推断的，阶段 1 先写测试复现。
- **任务只通了一半。**
  - WMS 的作业会推到 HR「现场派工」。
  - HR 的派工名单下发到 WMS 后，只用来**拦住**没被派的人（`wms/ext/hrsync.py:471-475`），不会出现在 PDA 的任务列表里。
  - HR 自己建的作业永远到不了 WMS：HR 从来不调用 WMS 的任务入口（`wms/main.py:1798`）。
- **工人和甲方从 HR 进不了 WMS。** 工人登录后永远进手机门户（`frontend/src/App.jsx:193-195`），甲方账号会被转到 `/client-bi`（`App.jsx:203-205`）。菜单里给这两类人的「客户仓 WMS」入口（`frontend/src/router/index.jsx:27`）其实打不开。

### 1.2 有一点要换个说法

"WMS 直接接在 HR 里面"，建议理解为：**由 HR 管理、由 HR 开通、从 HR 进入**，用户用起来就是一个系统。但 WMS 仍然是单独的服务、单独的数据库，不把代码和数据并进 HR。理由有四条：

1. **数据保护（DSGVO）。**
   - WMS 里有终端客户的数据：退货买家的姓名和地址、面单照片、设备里的个人数据，还有卖家的库存和运单号。这些我们是按每家甲方或卖家的指示处理的，要逐家签 AVV（Art. 28，见 `docs/WMS作业中枢与仓库方系统对接方案.md` 8.1），并按约定期限删除。
   - HR 里是员工的工资、合同、健康信息和证件。
   - 两类数据的用途、负责人、删除期限都不一样。放进同一个库，一次权限漏洞、一份备份、一次泄露就会同时牵涉两类数据。
2. **甲方账号。** WMS 有客户门户（OMS），甲方和卖家会登录进来。如果客户门户和工资单在同一个应用、同一个库里，任何一个越权 bug 都可能把员工数据露给外部客户。
3. **故障隔离。** 仓库扫描高峰或 WMS 出 bug，不能让打卡和工资月结停下来；HR 发新版本，也不能让仓库停工。
4. **按仓隔离。** WMS 里每个仓是一个 tenant，所有查询都按 tenant 过滤。少数甲方合同要求单独数据库的，可以给它单独部署一套 WMS，HR 照样能管（6.1）。

### 1.3 三个方案

| | A 全部并进 HR | B HR 当控制台 + 一个多仓 WMS 服务（推荐） | C 维持现状 |
|---|---|---|---|
| 做法 | WMS 的代码和表并进 `backend/` 和 HR 数据库，只部署一个服务 | HR 的仓库是主数据。在 HR 点「开通 WMS」，自动在 WMS 服务里建这个仓（tenant）并配好密钥；人员名单和派工由 HR 下发；从 HR 一键进入 | 每个仓单独部署一套 WMS，手工生成和粘贴对接码 |
| 能否实现你的思路 | 能 | 能 | 不能 |
| 数据边界 | 打破（终端客户数据进了 HR 的库） | 保持 | 保持 |
| 改动量 | 很大。WMS 主程序 3400 多行，另有约 30 个模块；导入时的副作用、约 400 处写死的路径、后台循环都要重写（见 4.8）。估计要几个月 | 中等。分三个阶段（第 3 节），每个阶段都能单独上线；大部分复用现有通道（对接码里的内容、下发快照、作业上推、单点登录） | 无 |
| 运维 | 一个服务 | HR 一个服务，WMS 一个服务加一个库（现在本来就需要） | 每个仓一套服务和一个库，仓越多越多 |
| 风险 | 一出错全部停；客户门户和工资在一起 | 平台密钥要管好；第二家甲方进同一套 WMS 之前要先补几处隔离（6.3） | 任何工人能进任何仓的权限漏洞一直存在；每开一个仓都要走 25 步 |

**推荐 B。** 代价有三项：
- 新增一个共享密钥 `WMS_PLATFORM_KEY`，WMS 配成环境变量，HR 那边配同一个值（3.f）。
- WMS 从"每个仓一套部署"改成"默认一套多仓部署，由 HR 管"；只有甲方合同要求时才给它单独部署一套。`wms/README.md` 和 `wms/PARTNER_WMS_TEMPLATE.md` 开头的部署说法已改（3.g）。
- 阶段 2 多出一条数据流（人员名单下发，4.1），上线前要写进处理活动记录。

### 1.4 已拍板的决定（默认值，可随时改）

下面五条是老板 2026-11 接受的默认值，**可随时改**。改了只影响以后：价格和账单按版本生效，不追溯以前的账单。

| # | 问题 | 决定 | 在哪个阶段做 |
|---|---|---|---|
| 1 | 同一甲方内部怎么分开管（如 Amazon 鲁尔区和南部各配一个区域经理） | 按片区分：任命写「甲方 + 片区」，取交集（3.b）。片区以外的分组（如同一片区里 Amazon 的两个仓分给两个人）现在不做；真要时，在甲方-仓库关联上加一个 `site_group` 标签，任命去匹配它 | 阶段 1 |
| 2 | 合同级价格先做哪种 | 只做客户应收（customer_receivable）。员工工资价、分包价仍只挂在工作包上 | 阶段 3 |
| 3 | 旧的仓库价怎么迁 | 系统生成价格建议单，财务逐条点「采用」才生效；不自动生效，以前的账单不变 | 阶段 3 |
| 4 | 账单从哪里读甲方的仓 | 改读甲方-仓库关联，不再读财务客户上的仓库字符串 `Customer.warehouse_codes`；单独做，补账单测试 | 阶段 3 |
| 5 | 下发给 WMS 的人员名单带不带姓名 | 带「名 + 姓的首字母」（如「Ahmed K.」），只在我们员工用的界面里显示，客户门户和甲方账号永远看不到；设置里可以改成「只带工号」 | 阶段 2 |

## 2. 目标模型

### 2.1 实体，以及以谁为准

| 实体 | 在哪边 | 说明 |
|---|---|---|
| 甲方 `Customer` | HR | 我们的客户，也就是仓库运营方，如 Amazon。开票信息在「财务 › 客户」 |
| 甲方-仓库关联 `CustomerWarehouseLink` | HR | **一个甲方有哪几个仓的唯一来源。** 多对多，共用现场在每家甲方下各有一条。在「① 甲方 × 仓库」维护。工作包、甲方任命、SLA 都读它 |
| 仓库 `Warehouse` | HR | 主数据。`zone` = 片区，`biz_line` = 公司线。新增 `wms_mode`（2.3）。仓库代码到处都是连接键，开通 WMS 后**不再改代码** |
| 任命 `StaffScopeAssignment` | HR | 范围：片区、甲方、仓、工作包；甲方任命可以加限一个片区（3.b） |
| WMS 实例 `WmsInstance` | HR | 一个仓在 WMS 里的登记。HR 托管的（`deployment_id` 不为空），每个仓最多一个开着的；`tenant_slug` = 仓库代码的小写（老实例保留原来的 slug）。HR 托管的还存加密的推送密钥 `ingest_key_cipher`、发给 WMS 的模式、最近同步时间和错误 |
| WMS 部署 `WmsDeployment` | HR | 每套 WMS 服务登记一条：地址 + 平台密钥（加密存放，只显示末 4 位），在「客户仓 WMS › WMS 部署」维护。默认一套共享的多仓部署；甲方合同要求单独部署时再登记一套。服务器设了 `WMS_PLATFORM_URL` 和 `WMS_PLATFORM_KEY` 时自动登记一套默认的 |
| WMS 仓 `Tenant` | WMS | 由 HR 调平台接口来建和更新（3.e）。新增 `wms_mode`、`active`、`managed_by` 三个字段。**不加 `group_code`**：WMS 不需要知道甲方和片区 |

**不建**：仓群表 `WarehouseGroup`、`Warehouse.group_id`、仓群路由和「仓群」页签、按仓群任命（scope_type `group`）、仓群价目表、`Tenant.group_code`。

**名词注意。** HR 的「甲方」是我们的客户，也就是仓库运营方，如 Amazon。WMS 的「货主」是库存的主人，也就是卖家。甲方只在 HR 里，货主只在 WMS 里。

### 2.2 层级和导航

层级是：**甲方 → 片区 → 仓库 → WMS 模式 → WMS 仓**（slug = 仓库代码小写）。

- 甲方 → 仓库：由甲方-仓库关联给出。共用现场在每个甲方下面都出现一次。
- 片区 → 仓库：`Warehouse.zone`。
- 仓库 → WMS 仓：一个实体仓就是一个 tenant。WMS 的库位没有"哪栋楼、哪个仓"这一层（`wms/main.py:267-282`），几个仓没法放进同一个 tenant。
- 自营仓（没挂甲方的仓）放在最后一组「自营 / 未挂甲方」。
- 这棵树只在 HR 里用：菜单、任命范围、报表。阶段 2 的「仓库作业」页（4.7）和关系网的筛选都按它画。

### 2.3 每个仓的 WMS 模式

| 模式 | 什么时候用 | 开通时 WMS 做什么 |
|---|---|---|
| `none` 不用 WMS（默认） | 甲方用自己的系统（如 Amazon FC），我们只派人 | 不建 WMS 仓，不能点「开通」。作业靠 HR 现场派工、打卡、导入来记录 |
| `labour` 只记作业 | 卸柜场、项目现场：要在 PDA 上接任务、计件、拍照留证据，但不管库存 | 建 WMS 仓，只预置最少的库位（如月台） |
| `hub` 作业中枢 | 甲方或其仓库方的系统给我们发工单，库存在对方系统里 | 建 WMS 仓，预置收货、储存、隔离、电池隔离位 BATT-Q01、月台、拣货；外部系统和工单映射按甲方另配 |
| `stock` 自营仓（暂不开放） | 我们没有自己的仓（老板已定，`docs/实施总计划_打卡人员与WMS.md` Y1、K14）。不能新建或改成这个模式（HR 返回 422）；已经是 `stock` 的仓照常同步，列进模式切换报告，转成 `hub` | 库位同 `hub`。WMS 的收费和所有自营功能只在「模式 = `stock` 并且自营仓开关 `WMS_ALLOW_STOCK` 打开」时运行，生产环境不开（实施总计划 0.10） |

- 预置库位只在第一次建仓、而且这个仓一个库位都没有时做；从不删除任何数据。名称以后可以在 WMS 里改。
- 为什么要预置：现在只有演示数据会建库位（`wms/main.py:3254-3259`），新仓一个库位都没有。退货模式 A 没有普通隔离位就直接 409（`wms/ext/return_units.py:509-516`）；电池隔离位现在是用到时才临时建（`return_units.py:519-531`）。
- 首期模式只决定三件事：建不建 WMS 仓、预置哪些库位、HR 页面上怎么显示。按模式隐藏 WMS 菜单放到以后。

### 2.4 人：谁出现在哪个仓的 WMS

规则只有一条：**今天能在这个仓干活的人 = 家仓是这个仓的人 + 当天在这个仓有驻场安排的人**。这条规则就是 `employee_site_codes`，打卡、点名、现场派工、资质快照现在都已经在用它（`backend/services/qualification.py:345-356`）。

| 谁 | WMS 角色 | 账号怎么来 | 什么时候失去权限 |
|---|---|---|---|
| 工人（今天在这个仓） | worker | 阶段 1：第一次从 HR 单点登录时建（现状）。阶段 2：HR 下发名单，WMS 预先建号，账号用工号，姓名按 1.4 第 5 条 | 阶段 1：不在这个仓的人从 HR 进不去（3.c）。阶段 2：名单里没有他了（驻场结束、家仓改了、离职），下一轮同步（约 1 分钟）就停用 |
| 组长（工作包在这个仓） | 先仍是 worker（用 PDA），在 HR「现场派工」里派活。以后给 WMS 加「组长」角色：能在后台派活，不能改设置 | 同上 | 任命结束 |
| 仓库经理、区域经理、运营总监（任命范围包含这个仓：片区、甲方、甲方 ∩ 片区、仓或工作包） | admin（进 WMS 后台） | 单点登录时按 HR 的任命给 | 任命结束（现在已经会撤销：`backend/routers/staffing.py:643-644,681-682`） |
| 甲方或卖家账号 | client（客户门户），带货主代码。实施总计划 0.10 起，自营功能关着时 client 角色停用（登录和单点登录都拒绝）；甲方操作员的新角色在实施总计划 4.9 | 在 HR 里按人设置（`WmsUserLink`，现有功能） | HR 里取消 |
| HR admin | admin | 现有 | — |

### 2.5 任务：两个方向

| 方向 | 现在 | 要加的 | 阶段 |
|---|---|---|---|
| WMS 作业 → HR 现场派工 | 已经有了。每 60 秒上推入库、卸柜、波次、退货、增值服务和普通任务（`wms/ext/hrjobs.py:343`），HR 在 `work_jobs.py:662` 接收 | 不变 | — |
| 作业记录（计件） | 已经有了。WMS 发件箱推到 `/api/v1/ext/operations` | 修丢数据的漏洞（3.d） | 1 |
| HR 派工名单 → WMS | 只下发工号名单，用来拦住没被派的人（`wms/ext/hrsync.py:471-475`） | PDA 任务列表按名单显示：派给我的置顶并标「HR 派工」，派给别人的不显示（4.4） | 2 |
| HR 自己建的作业 → WMS | 没有 | 下发快照带上这些作业，WMS 把它们建成任务；完成后回推，更新的是同一条 HR 作业（4.5） | 2 |

### 2.6 数据边界（规则不变，这里写清楚）

- **HR 永远不存**：SKU、条码、序列号、批次、库位、LPN、终端客户的姓名和地址、运单号、库存。
- **WMS 永远不存**：工资、合同、证书文件、健康 / 怀孕 / 未成年标记、私人地址、证件。HR 的应收价和工资价也不进 WMS。
- **WMS 永远不计费。** 计费只在 HR，按工作包价或合同价（`docs/实施总计划_打卡人员与WMS.md` Y6、K14、K15）。WMS 里不产生任何费用；切换时挂着的卖家费用由管理员带原因作废（实施总计划 0.10）。
- **平台开通接口（3.e）不传人员数据。** 只传仓库代码、名称、模式、状态、HR 地址和两把密钥；可选的首个管理员只有用户名和显示名。
- **人员名单（阶段 2）带短名。**
  - 默认"名 + 姓的首字母"（如「Ahmed K.」），设置里可以改成"只带工号"（1.4 第 5 条）。
  - 只在我们员工用的界面里显示（后台、PDA）；客户门户和甲方账号永远看不到工人姓名。两个例外，都由 HR 出、不经 WMS：派遣（AÜG）甲方每周的工时证明《Stundennachweis》逐人逐天带全名；承揽 / 服务现场安保要的门禁名单（姓名、公司、此刻是否在场，不带工号和工牌码）。见 `docs/实施总计划_打卡人员与WMS.md` K17、4.3、4.6。
  - 现在单点登录会把 HR 的显示名带进 WMS（`backend/services/wms_sso.py:80`、`wms/ext/sso.py:92`）。阶段 2 起也按同一个设置。
  - 已补进 `docs/WMS作业中枢与仓库方系统对接方案.md` 第四节（表下「人员名单这条数据流」：字段、用途、接收方、保存期）。处理活动记录条目和员工告知（中文、德文）的草稿在 `docs/人员名单下发_处理活动记录与员工告知.md`，需数据保护顾问确认；做完之前「人员名单同步」开关保持关（默认关）。
- **已知有问题、本方案不改的地方，记在这里**：作业标题里带了柜号和 ASN 号，外部单号进了 HR 的 `external_ref`（`wms/ext/hrjobs.py:89-98,228-246`）。

## 3. 分阶段计划，以及阶段 1（本轮）的做法

### 3.1 三个阶段

| 阶段 | 内容 | 状态 |
|---|---|---|
| 阶段 1（本轮） | a 仓库的 WMS 模式 + 「仓库」页；b 甲方 ∩ 片区任命；c WMS 权限跟着仓库走（安全修复）；d 计件记录静默丢失的修复；e WMS 平台开通接口；f HR 一键「开通 / 同步 WMS」，新开的仓不再复制粘贴对接码；g 文档 | 代码已完成（3.2）；还没上线 |
| 阶段 2 | 人员名单自动建号（按 1.4 第 5 条的姓名规则）；驻场结束就停用账号；工人手机门户「仓库扫码作业」；HR 派工显示到 PDA；HR 建的作业变成 WMS 任务；按仓总览；「仓库作业」菜单（甲方 → 片区 → 仓） | 代码已完成（4.0）；人员名单同步默认关，还没上线 |
| 阶段 3 | 合同级价格（只做客户应收）；旧仓库价和 `OperationType.client_rate` 走建议单迁移；账单的甲方仓范围改读甲方-仓库关联；退役旧价格字段 | 未开始 |

每一项都能单独上线，也能单独关掉（6.7）。阶段 3 的价格设计写在 `docs/WMS作业中枢与仓库方系统对接方案.md` P0-7 下面的「价格模型：合同价 + 工作包例外」，这里只列步骤（第 5 节）。

### 3.2 阶段 1 状态表

2026-11-03 按代码逐项核对过。「已完成」指代码和自动测试都在；正式上线（部署共享 WMS、设密钥、处理老实例）见表下「还没做」。

| 项 | 哪边 | 状态 | 实际文件和测试 |
|---|---|---|---|
| a 仓库的 WMS 模式 + 「仓库」页 | HR | 已完成 | `backend/models/warehouse.py`（`wms_mode`，四个值）；`backend/database.py`（`_add_warehouse_wms_mode`，SQLite 和 PostgreSQL；加列时已开着 WMS 的仓设成 `hub`，其余 `none`）；`backend/schemas/warehouse.py`（仓库代码去空格、转大写，`[A-Z0-9-]{2,10}`）；`backend/routers/warehouses.py`（新建、编辑，重复代码 409，列表带关联甲方、工作包、今天可上岗、WMS 状态）；`frontend/src/pages/WarehouseRates.jsx`；`frontend/src/router/index.jsx`（菜单「仓库」）；`frontend/src/i18n/zh.json` 等（`nav.warehouse_rates` 改成「仓库」）。测试：`backend/tests/test_wms_provisioning.py`（模式校验、加列迁移、建仓代码）、`backend/tests/test_warehouse_wms_pages_ui.py`、`backend/tests/test_warehouse_wms_fe_docs.py` |
| b 甲方 ∩ 片区任命 | HR | 已完成 | `backend/models/domain.py`（`ck_staff_scope_target_v2`）；`backend/database.py`（`relax_staff_scope_target`：PostgreSQL 删旧约束建新约束；SQLite 选了重建一次表，行和索引都保留）；`backend/services/access.py`；`backend/routers/staffing.py`；`backend/routers/management_reporting.py`；`frontend/src/pages/StaffingAssignments.jsx`（「限片区」）。测试：`backend/tests/test_scope_customer_zone.py` |
| c WMS 权限跟着仓库走 | HR | 已完成 | `backend/services/wms_sso.py`（`access_for`：工人只进今天能上岗的仓，没填仓库代码的实例只给 admin 和单独授权的人；`revoke_lost`；每天的 `revoke_ended_placements`）；`backend/routers/wms_links.py`（列表和进入）；`backend/routers/staffing.py`（驻场结束、取消、缩短当场收回）；`backend/routers/employees.py`（改家仓、副仓后收回）；`backend/services/terminations.py`（每天跑一次驻场到期收回）。测试：`backend/tests/test_wms_access_scope.py`、`backend/tests/test_wms_sso.py` |
| d 计件记录静默丢失 | HR + WMS | 已完成 | HR：`backend/routers/operations.py`、`backend/services/ops_ingest.py`（按作业日期认驻场，记录带上驻场和工作包）、`backend/routers/external.py`（卸柜记录同样认驻场）；完成或取消时没填截止日的驻场，截止日记成当天（`backend/routers/staffing.py`）。WMS：`wms/main.py`（HR 在 200 里拒收的行记「卡住」并写「HR 拒收：原因」，不自动重发，每轮开一条异常；推送的作业日期按 `WMS_TIMEZONE` 算）。测试：`backend/tests/test_ops_placed_workers.py`、`wms/tests/test_platform.py`、`wms/tests/test_link_hardening.py` |
| e WMS 平台开通接口 | WMS | 已完成 | `wms/ext/platform.py`（ping、建仓 / 更新、查状态、停用）；`wms/main.py`（`Tenant` 加 `wms_mode`、`active`、`managed_by` 并自动补列；停用后登录、已打开的会话、开放接口和 ERP 任务都拒；HR 托管的仓不能在 WMS 里粘贴对接码、断开或手填 ERP 密钥）；`wms/ext/sso.py`；`wms/ext/monitor.py`（后台循环跳过停用的仓）；`wms/ext/openapi.py`。约定里没写的三处已定：停用后会话下一次请求就拒；钉了 `WMS_INSTANCE_SLUG` 的部署收到别的仓回 409；每次开通或同步后，因没连上或钥匙被拒而卡住的条目重新排队，HR 因自己的原因拒收的（「HR 拒收：…」）不重排、等人点「重试」。测试：`wms/tests/test_platform.py`、`wms/tests/test_link_hardening.py`、`wms/tests/test_hrlink.py` |
| f 一键「开通 / 同步 WMS」 | HR | 已完成 | `backend/models/wms_link.py`（`WmsDeployment`；`WmsInstance` 加 `deployment_id`、`ingest_key_cipher`、`wms_mode`、最近同步时间和错误）；`backend/database.py`；`backend/routers/wms_links.py`（部署登记和测试连接、开通 / 重新开通 / 同步 / 停用、查状态）；`backend/routers/warehouses.py`（只有 admin）；`frontend/src/pages/WarehouseRates.jsx`；`frontend/src/pages/WmsLinks.jsx`。测试：`backend/tests/test_wms_provisioning.py`、`backend/tests/test_wms_pairing.py`（手工对接照旧）、`backend/tests/test_warehouse_wms_pages_ui.py`、`backend/tests/test_warehouse_wms_fe_docs.py` |
| g 文档 | 文档 | 已完成 | 本文 `docs/HR与WMS仓库打通方案.md`；`docs/WMS作业中枢与仓库方系统对接方案.md`（P0-7 价格小节）；`docs/WMS对接HR说明.md`（加了一键开通）；`wms/README.md`、`wms/PARTNER_WMS_TEMPLATE.md`（默认一套多仓部署）；`backend/routers/knowledge.py`。测试：`backend/tests/test_warehouse_wms_fe_docs.py` |

还没做（阶段 1 范围内，老实说）：
- **上线。** 部署一套共享 WMS、设 `WMS_PLATFORM_KEY`；在 HR「客户仓 WMS › WMS 部署」登记，「测试连接」显示「通过」；按 6.1 的检查清单处理老实例。
- **共享部署的隔离（6.3）只做了一部分。** 已做：AI 配置按仓分开（`wms/ext/ai_admin.py`）；没钉仓的登录页只用 `WMS_HR_URL`，按 `?slug=` 给这个仓的链接。没做：`HR_JOBS_URL`、`WMS_SSO_SECRET` 仍是整个部署共用的变量（HR 托管的仓有自己的单点登录密钥，不受 `WMS_SSO_SECRET` 影响；`HR_JOBS_URL` 设了会把所有仓的作业推到同一个地址），共享部署里必须留空；有多个仓又设了这两个变量时的启动警告还没加。
- **WMS 同步队列的「HR 拒收」计数。** 被拒的行算在「卡住」里，原因写在「错误」列，并在异常中心开一条说明找谁；接口（`GET /api/v1/settings/hr-link` 的 `outbox.rejected`）已经有单独的数，「系统设置 › 对接 HR 系统」页面上还没单独显示。
- **自动同步。** 名称、模式、启用状态改了以后，要手动点「同步到 WMS」（页面会提示）；自动同步放到以后。

### 3.3 阶段 1 怎么做

2026-11-02 原稿的 3.a（仓群模型、`warehouse_groups` 路由、「仓群」页签、加入仓群时自动补甲方关联、按仓群任命）**整节作废**。本版的 3.a 改为「WMS 模式 + 仓库页」，并新增 3.b「甲方 ∩ 片区任命」。3.a、3.b、3.c、3.d 互不依赖，可以同时做；3.e 和 3.f 按同一份接口约定（3.e）两边同时做，3.f 还要用到 3.a 的 `wms_mode`。

### 3.a 仓库的 WMS 模式 + 「仓库」页（HR，S–M）

做什么：
- **模型。** `Warehouse` 加 `wms_mode`，默认 `none`，只接受 `none`、`labour`、`hub`、`stock` 四个值。新列在 `backend/database.py` 启动时补上，SQLite 和 PostgreSQL 都要（PostgreSQL 写法同 `_add_column_if_missing`，`database.py:391-406`）。老库加列的那一次，已经开着 WMS 实例的仓设成 `hub`（配对过的 WMS 现在就是这种用法），其余全部是 `none`；以后管理员改过的模式不会被覆盖。
- **接口。** 建仓和改仓的请求体（`backend/schemas/warehouse.py`）加 `wms_mode`，返回里也带上。
  - **更正原稿 :130。** 原稿说仓库更新接口"只能改费率和地址"，不对。后端的 `WarehouseUpdate`（`backend/schemas/warehouse.py:57-78`）早就接受名称、片区、地址、负责人、电话、公司线、状态；限制只在前端页面 `frontend/src/pages/WarehouseRates.jsx`。
  - 写权限沿用现在的接口：建仓和改仓都只有 admin（`backend/routers/warehouses.py:146-165`、`:196-234`）。
- **页面。**
  - 菜单「仓库价格配置」改名「仓库」（`frontend/src/router/index.jsx:36`，菜单不再用 `nav.warehouse_rates`）。仪表盘的仓库数还用这个键，各语言的文字（`frontend/src/i18n/*.json`）也改成了「仓库」。
  - 仓库代码：去掉空格、转大写，只能用英文字母、数字和横线，2 到 10 位；重复的代码（不分大小写）回 409。
  - 加「新建仓库」按钮。后端的 POST 早就有了（`warehouses.py:146`），只是页面上没有入口。
  - 可以编辑名称、片区、公司线、状态、WMS 模式。片区是自由文本（`String(20)`），而任命按文字精确匹配（`access.py:246-257`），所以做成"从现有片区里选，或者填一个新的"，免得同一个片区写成两种写法。
  - 显示这个仓关联的甲方（只读，数据来自「① 甲方 × 仓库」，带一个跳过去编辑的链接）。不在仓库页上另存一份甲方。
  - 「WMS」区块见 f。
  - 「结算价格」区块（旧的仓库价 `Warehouse.rate_*`）本轮不动，阶段 3 迁走后删掉（5.4）。
  - 页面加流程块（ProcessGuide）：建仓（代码、片区、公司线）→ 在「① 甲方 × 仓库」关联甲方（自营仓跳过）→ 合同和工作包 → 安排人 → 选 WMS 模式 → 开通 WMS。

验收测试：
- `wms_mode` 只接受四个值，别的值返回 422；老库启动后自动加列，已开着 WMS 的仓是 `hub`，其余是 `none`。
- 名称、片区、公司线、状态、模式都能改、能保存；非 admin 改仓库被拒。
- 前端构建通过，「仓库」页有流程块。

### 3.b 甲方 ∩ 片区任命（HR，M）

做什么：
- **规则。** `scope_type='customer'` 的任命允许同时填 `region_code`，意思是"这个甲方关联的仓里，`Warehouse.zone` 等于 `region_code` 的那些"。不加新的范围类型。
- **要改四处：**
  - 约束 `ck_staff_scope_target`（`backend/models/domain.py:241-250`）：customer 分支允许 `region_code` 非空。
    - PostgreSQL 老库：删掉旧约束再建新约束，做法同 `_payslip_unique_per_employer`（`backend/database.py:701-710`）。
    - SQLite 老库：约束写在建表语句里，`ALTER TABLE` 改不了。要么重建一次这张表，要么放宽库约束、改在接口里校验。实施时选定一种，写进 3.2，并写测试。
  - `warehouse_scope_query`（`backend/services/access.py:234-282`）：现在几条任命只能取并集（`or_`），在里面加一个分支："甲方关联的仓 且 zone = region_code"。
  - `_scope_target_codes`（`backend/routers/staffing.py:376-394`）：带片区的甲方任命同样取交集。
  - 按仓反查负责人（`backend/routers/management_reporting.py:80-99`，这一段不走 `warehouse_scope_query`）：带片区的甲方任命，要求仓的 zone 相符。
- **页面。** 「驻场编制」的任命表单（`frontend/src/pages/StaffingAssignments.jsx`）选了甲方之后，多一个可选的「限片区」，选项来自这个甲方关联的仓的片区。
- 一个甲方的仓跨两个片区、要分给两个人 → 任命两条。
- 任命变更后撤销 WMS 权限，沿用现有的 `revoke_lost`（`staffing.py:643-644,681-682`）。

验收测试：
- Amazon 关联 A（鲁尔东）、B（鲁尔东）、C（南部）。任命「Amazon ∩ 鲁尔东」的区域经理只看到 A、B；「Amazon」不限片区看到 A、B、C；纯片区任命「南部」看到 C 和南部其他甲方的仓。
- 共用现场：QA2 同时关联 TEST Amazon 和 TEST TEMU。任命「TEST TEMU ∩ TEST-鲁尔西」能看到 QA2，看不到 TEST TEMU 在南部的 QA3。
- 按仓反查负责人：C 的负责人里没有「Amazon ∩ 鲁尔东」那位。
- 原来四种任命的结果不变，现有测试照样通过。
- PostgreSQL 老库和 SQLite 老库升级后，都能存这种任命。

### 3.c WMS 权限跟着仓库走（安全修复，HR，S）

做什么：
- **工人**：只能进 `employee_site_codes` 今天包含的仓，也就是家仓加上当天有效的驻场安排，和打卡、点名、现场派工同一条规则。账号找不到对应的员工档案（`Employee.user_id`）→ 不能进。
- **组长**：沿用 `site_warehouse_codes`（自己工作包所在的仓）。
- **经理**：沿用任命范围，包括 b 的甲方 ∩ 片区。
- **实例没填仓库代码**：只有 HR admin 和单独授权（`WmsUserLink`）的人能进，其他人一律不能进。
- 单独授权照旧优先：管理员在「谁能进入」里明确给了的，就按给的算。
- 「客户仓 WMS」的列表（`backend/routers/wms_links.py:47`）和进入（`:229`）都用这条规则，所以工人只看到今天能进的仓。
- **收回（已做）。** 这个人进不了的仓，HR 通知那套 WMS（`/api/v2/sso/revoke`）停用他在那里的账号，会话随之结束：在「驻场编制」里结束、取消或缩短驻场时当场通知；改了家仓或副仓时当场通知；驻场到了截止日自己结束的，第二天的定时任务通知（`revoke_ended_placements`，截止日当天还能进）。WMS 连不上不挡 HR 的操作，那边的会话最长到过期（10 小时，`wms/main.py:941-946`）。
- **本轮不做的**：按名单在 WMS 里预先建号、名单里没有了就停号，属于阶段 2（4.1、4.2）。

验收测试：
- 工人家仓 A → 进 A 成功，进 B 被拒。
- 工人家仓 B、今天驻场在 A → 进 A 成功；把驻场截止日改成昨天 → 进 A 被拒。
- 没有员工档案的工人账号 → 哪个仓都进不去。
- 实例没填仓库代码：admin 能进；普通经理和工人进不去；单独授权的人能进。
- `backend/tests/test_wms_sso.py:55-56` 改成断言新规则。

### 3.d 计件记录静默丢失（HR + WMS，S）

现状（读代码推断，先写测试复现）：
- HR 收作业记录的接口（`/api/v1/ext/operations`，和 `/ops/ingest` 是同一个）只放行家仓或副仓是这个仓的人（`backend/routers/operations.py:614-621`）。
- 只靠驻场安排进这个仓的人，能通过 WMS 的资质门禁，因为快照名单用的是 `employee_site_codes`（`backend/services/qualification.py:345-356`）。
- 他的记录到了 HR 被拒，但拒收是放在 HTTP 200 里的行级错误「员工不在当前账户的数据范围内」（`backend/services/ops_ingest.py:842-844`）。
- WMS 发件箱看到 200，就把这一条记成「已发送」（`wms/main.py:1104-1105`）。这条计件记录就没了，谁也不知道。

做什么：
- **HR**：放行规则改用 `employee_site_codes`，并且按**每条记录的作业日期**算：那一天的家仓，加上那一天有效的驻场安排。
- **WMS**：HR 回的 200 里有行级错误时，这一条不记「已发送」，记「卡住」，错误写「HR 拒收：」加 HR 给的原因，不自动重发；每轮在异常中心开一条，说明被拒是什么意思、找谁、改好后点「重试」。发件箱状态接口（`wms/main.py:927-938`）单独数出被拒的条数（`outbox.rejected`）；「系统设置 › 对接 HR 系统」页面上单独显示这个数还没做（3.2）。
- 收进来的记录照旧是「待确认」（`auto_confirm=False`，`operations.py:622-626`），不会自动进工资。这项修复只是把丢掉的记录补回来，不扣任何人的钱。

验收测试：
- 只靠驻场安排进 A 的工人，在 A 的 WMS 里计件 → HR 里出现一条待确认记录。
- 作业日期那天驻场已经结束 → HR 拒收；WMS 这一条是「卡住」并写着「HR 拒收：原因」，不是「已发送」；发件箱状态接口里能看到被拒条数。
- 家仓员工的记录和以前一样。

### 3.e WMS 平台开通接口（WMS，M）——接口约定 P1

HR 和 WMS 两边都按这一份约定做，不能各改各的。

- **开关和认证**
  - WMS 环境变量 `WMS_PLATFORM_KEY`，至少 32 位。没设 → 所有平台接口都回 404，等于功能关闭。
  - 请求头 `Authorization: Bearer <平台密钥>`，用 `hmac.compare_digest` 做常量时间比较。密钥错 → 401，返回里不说为什么错，也不能从响应时间看出来。
- **`PUT /api/v1/platform/tenants/{slug}`：建仓或更新，重复调用结果一样。**
  - slug = HR 仓库代码的小写，只能是小写字母、数字和连字符，2–40 位。
  - 请求体：`name`、`warehouse_code`、`wms_mode`（`labour`、`hub` 或 `stock`）、`active`（布尔）、`hr_url`、`sso_secret`、`ingest_key`，可选 `admin: {username, display_name}`，可选 `adopt`。
  - 仓不存在 → 新建，`managed_by='hr'`；存在 → 更新。
  - 写入 `erp_warehouse_code` = `warehouse_code`、`hr_url`、单点登录密钥（加密方式和粘贴对接码一样，`encrypt_key`，`wms/main.py:843-846`）、HR 推送密钥（放在粘贴对接码现在放的地方，`erp_key_ciphertext`）、`hr_linked_at`。字段和写法参照 `wms/main.py:2325-2345`。
  - 第一次建仓、而且这个仓一个库位都没有时，按模式预置库位（2.3）。从不删除任何数据。
  - 返回：`{slug, tenant_id, created, wms_mode, active, locations_seeded, console_url, pda_url}`。
  - 手工建的仓（`managed_by` 是空或 `manual`）只有请求里带 `adopt: true` 才接管；否则回 409「这个 WMS 仓是手工建的，确认接管请加 adopt」。
- **`GET /api/v1/platform/tenants/{slug}`：查状态，不含任何密钥。** 返回 `{slug, name, warehouse_code, wms_mode, active, managed_by, hr_linked, users（按角色的账号数）, last_push_at, last_downlink_at}`。
- **`POST /api/v1/platform/tenants/{slug}/deactivate`：停用。** `active=false` 之后：
  - 登录（`wms/main.py:1187-1197`）和单点登录（`wms/ext/sso.py:56`）都被拒，提示是中文；
  - 后台循环跳过这个仓（`wms/ext/monitor.py:187,209`）；
  - 数据全部保留。不提供删除。
- **新字段。** `Tenant`（`wms/main.py:84-97`）加 `wms_mode`、`active`、`managed_by`。WMS 的 `ensure_added_columns`（`wms/main.py:3371`）在 SQLite 和 PostgreSQL 上都会自动补列；老仓的 `active` 是 true，`managed_by` 是空（等于手工建的）。
- **约定里没写、实施时定下来的（也记在 3.2 的 e）：**
  - 已经登录的会话，停用后下一次请求就拒：`current_user`（`wms/main.py:949-959`）也查仓是否停用。
  - 钉了 `WMS_INSTANCE_SLUG` 的部署（`wms/main.py:59`）收到别的 slug，回 409；「测试连接」的 ping 会带回 `instance_slug`。
  - 开通或同步之后，因没连上或钥匙被拒而卡住的发件箱条目，像粘贴对接码那样重新排队；HR 因自己的原因拒收的（「HR 拒收：…」，3.d）不重排，等人点「重试」。
  - 停用的仓，客户的开放接口密钥（`/openapi/v1/*`）和 ERP 推任务（`/api/v1/integrations/erp/tasks`）也回 403「这个仓的 WMS 已停用」。
  - HR 托管的仓（`managed_by='hr'`），WMS 管理员不能再粘贴对接码、断开或手填 ERP 密钥（409），只能从 HR 开通、同步、停用。

验收测试（`wms/tests/`）：
- 没设 `WMS_PLATFORM_KEY` → 三个接口都是 404。设了、但没带或带错密钥 → 401，返回里没有原因。
- PUT 新建 → `created=true`，库位按模式预置好了；同样的请求再发一次 → `created=false`，没有重复的行。
- 已经有库位的仓 → 不预置（`locations_seeded` 为 0）。
- 手工建的仓不带 `adopt` → 409 中文提示；带 `adopt: true` → 接管，`managed_by` 变成 `hr`。
- 换了 `sso_secret` → 用旧密钥签的单点登录令牌被拒，新的能用；推送密钥同理。
- GET 的返回里没有任何密钥。
- 停用 → 登录和单点登录被拒（中文提示），后台循环跳过它，数据都在；再 PUT `active: true` → 恢复。
- 现有的粘贴对接码测试（`wms/tests/test_hrlink.py`）照样通过。

### 3.f HR 一键「开通 WMS / 同步到 WMS」（HR，M）

新开的仓一律走这里，不再生成和粘贴对接码。手工对接的老实例照旧（6.1）。

做什么：
- **WMS 部署登记（`WmsDeployment`）。** 在「客户仓 WMS › WMS 部署」每套 WMS 服务登记一条：地址 + 平台密钥（和那套 WMS 的 `WMS_PLATFORM_KEY` 是同一个值）。服务器设了 `WMS_PLATFORM_URL` 和 `WMS_PLATFORM_KEY` 时自动登记一套默认的。
  - 密钥加密存放，做法同 `backend/services/wms_sso.py:33-43`（`encrypt_secret`）和 `backend/services/ai_config.py:31-37`。
  - 任何接口都只返回末 4 位（同 `ai_config.hint`，`:49`），不返回原文，也不写进日志。
  - 地址必须是 `https://` 加域名（本机测试可用 `http://localhost`），不能直接写内网、本机或链路本地的 IP；改地址时必须重新填平台密钥，否则 400。
  - 「测试连接」调 WMS 的 `GET /api/v1/platform/ping`：能连上、平台接口开着、平台密钥对，才显示「通过」；平台接口没开（404）、密钥不对（401）、回答不是 WMS 平台接口的，都显示「失败」并写明原因。WMS 回的非 JSON 内容不显示也不保存。
  - 没登记 → 仓库页的 WMS 区块只显示「未配置 WMS 平台」，没有开通按钮。
- **开通 / 同步 / 停用**（只有 admin，别的角色回 403），步骤：
  1. 模式不能是 `none`，否则 422 中文提示；仓库停用了也是 422。slug：已有 HR 托管的实例就用它的 slug；没有就用仓库代码的小写（要符合 3.e 的格式）。
  2. 找到或新建这个仓的 `WmsInstance`（仓库代码 = 这个仓，地址 = 部署地址）和接入源。接入源复用 `_pairing_source`（`backend/routers/wms_links.py:176-191`），`default_warehouse` = 仓库代码。停用过的实例再开通时用回同一条（「重新开通」，同一个 slug）。
  3. 钥匙：HR 把推送密钥加密存在 `WmsInstance.ingest_key_cipher`（接入源 `IngestSource.key_hash` 只有哈希），单点登录密钥加密存在 `WmsInstance.secret_cipher`。第一次开通时两把都新生成；**同步把同一套钥匙再发一次，不换**；只有勾选「同步并更换密钥」（`rotate`）才两边同时换新的。
  4. **先**调 WMS 的 PUT（`active` 永远是 true：停用走「停用 WMS」，见下面），**成功之后**才在 HR 保存钥匙（新的推送密钥的哈希和密文、单点登录密钥的密文）、实例和模式。WMS 调用失败或连不上 → HR 什么都不改，只显示错误。
  5. 页面显示返回的结果：开通、重新开通还是同步（`what`），WMS 里新建还是更新、预置了几个库位、模式、钥匙换没换；「进入 WMS 后台 / 进入 PDA」用本系统账号直接进。审计记一条，不含任何密钥。
  - 这样做，一边换了钥匙、另一边没换的空档最小。手工对接的对接码一生成，旧钥匙就作废，要等 WMS 那边粘贴完才恢复（`wms_links.py:194-221`）。
- **停用 WMS。** 调 WMS 的 deactivate，WMS 确认后，HR 这边的实例和推送密钥一起停用；WMS 里的数据都保留，点「重新开通 WMS」恢复。WMS 连不上时可以勾选「WMS 连不上也停用」只在 HR 停用，页面写明原因，提醒那边还要有人再停一次。
- **接管手工建的 WMS 仓。** 平台接口回 409「手工建的」→ 页面说明后果，管理员确认后带 `adopt` 再发一次。
- **查状态。** 转调 WMS 的 GET，显示模式、是否 HR 托管、各角色的账号数、最近一次推送和拉取下发的时间。
- **哪些改动要同步。**
  - 名称、模式、启用状态：平台接口只收这几项。本轮同步是手动按钮，这几项改过之后页面提示「有改动，点同步」；自动同步放到以后。
  - **改了甲方关联或片区，不用同步 WMS。** WMS 不存甲方和片区，它们只决定 HR 里谁能进这个仓（b、c），下一次进入时就按新范围算。
  - 仓库停用，点「停用 WMS」：WMS 仓也停用，数据都留着。仓库停用了就不能再开通或同步（422）；仓库已停用而 WMS 还开着时，仓库页会提醒「请点「停用 WMS」」。
- **HR 托管的实例**在「客户仓 WMS」里不能改仓库代码和 slug，也不显示「生成对接码」。现在改了仓库代码，会出现"推送落到旧仓、下发返回 409"（`wms_links.py:65-79`）。
- **页面。** 仓库页的「WMS」区块：模式、状态，开通（停用过的显示「重新开通 WMS」）、同步、停用、查 WMS 那边的状态、进入后台和 PDA 的按钮，流程块（ProcessGuide）说明开通和同步各做什么。开通结果里另给这个仓自己的 WMS 登录页（地址带 `?slug=`，要用 WMS 自己的账号密码），只给没有本系统账号的人用。「客户仓 WMS」的实例卡片标「HR 托管」或「手工对接」。

验收测试（`backend/tests/`，用一个假的 WMS 接口）：
- 开通 → 有了实例和接入源，接入源的 `default_warehouse` = 仓库代码，slug = 代码小写。再点一次（同步）→ 不新增任何一行，两把钥匙不变；勾选更换密钥 → 两边都换新的。
- 停用后再开通 → 用回同一个实例和 slug，结果写「重新开通」。
- 发给 WMS 的请求带 `Authorization: Bearer` 平台密钥，请求体符合 3.e。
- WMS 返回 500 或连不上 → HR 的密钥哈希、密文、实例字段都没变，错误显示出来。
- 模式是 `none` → 422。
- HR 的任何接口返回里，都没有平台密钥、推送密钥、单点登录密钥的原文。
- 手工对接的老实例照样能生成对接码（`backend/tests/test_wms_pairing.py` 通过）。
- HR 托管的实例改仓库代码 → 被拒。

### 3.g 文档（S）

- 本文重写。
- `docs/WMS作业中枢与仓库方系统对接方案.md` 的 P0-7 下面加一小节「价格模型：合同价 + 工作包例外」（阶段 3 的设计，现在没有实施）。
- 知识库目录（`backend/routers/knowledge.py`）收录本文。
- 每个改到的流程页都要有流程块：HR 用 ProcessGuide（「仓库」页、驻场编制的任命），WMS 用 W.guide（「系统设置 › 对接 HR 系统」）。
- 跟着 e、f 改的（已改）：`docs/WMS对接HR说明.md`（加「一键开通」，对接码降为手工对接老实例的办法）；`wms/README.md`、`wms/PARTNER_WMS_TEMPLATE.md`（"每个仓一套部署"改成"默认一套由 HR 管的多仓部署，甲方合同要求时才单独部署"）。

## 4. 阶段 2：人、派工和菜单

### 4.0 阶段 2 状态表

2026-11-03 按代码逐项核对过。「已完成」指代码和自动测试都在；4.1–4.7 是原来的设计，留着对照。复核后改过的地方也写在这里：名单开关默认关、组长要有员工档案才进得了 PDA、WMS 不许给名单管的工号建本地密码账号、登录页不再能探出名单工号、只有本仓配对的 WMS 能关闭 HR 作业。

| 项 | 哪边 | 状态 | 实际文件和测试 |
|---|---|---|---|
| 4.1 人员名单按仓自动建号 | HR + WMS | 已完成；**开关默认关** | HR：`backend/services/wms_downlink.py`（快照的 `roster` 只在开关打开时带，每人工号、短名、HR 账号号、角色；`roster_enabled`、`roster_sync_state`）；`backend/routers/wms_links.py`（`GET / PUT /api/v1/wms/roster-sync`：打开要「已更新处理活动记录（VVT）」「已告知员工」两项确认，记审计）；`backend/routers/wms_downlink.py`（名单显示名设置）；`backend/services/settings_store.py`（`wms_roster_enabled` 默认关，「系统设置」的通用保存改不了它）；`frontend/src/pages/admin/Settings.jsx`（「人员名单同步」开关和两项确认、「人员名单带的名字」）。WMS：`wms/ext/hrsync.py`（`apply_roster`：按（仓，工号）建号或接管同工号本地账号，同工号别的本地账号停用；快照过期不停用任何人）；`wms/ext/sso.py`（先按 HR 账号再按工号合并）；`wms/main.py`（名单账号不能用密码登录，登录失败一律同一句话；不许给名单管的工号建本地密码账号）；`wms/ext/master.py`、`wms/static/sys.js`（账号来源、409 写在新建框里、合并掉的本地账号没有「启用」）；`wms/static/hrsync.js`。测试：`backend/tests/test_wms_roster_downlink.py`、`backend/tests/test_wms_phase2_fixes.py`、`backend/tests/test_wms_phase2_fe_docs.py`、`wms/tests/test_roster_sync.py`、`wms/tests/test_roster_ui_r11b.py`、`wms/tests/test_roster_ui_r11bfix.py` |
| 4.2 驻场结束就停用 | WMS + HR | 已完成（名单开关打开时） | WMS：`wms/ext/hrsync.py`（名单里没有了 → 下一轮停用）；`wms/main.py`（`sessions_valid_after`：停用、合并、HR 收回后，已打开的会话下一次请求回 401）；`wms/static/v2.js`、`wms/static/pda.html`（从 HR 进来的会话失效后不显示密码框，显示「你今天不在这个仓的 HR 名单里（驻场结束或改了家仓）：请从 HR「我的作业」进入，或找驻仓经理」和回 HR 的链接）。HR：`backend/services/wms_sso.py`（`revoke_lost`、`revoke_ended_placements`，开关关着时照阶段 1 收回）。测试：`wms/tests/test_roster_sync.py`、`wms/tests/test_roster_ui_r11bfix.py`、`backend/tests/test_wms_access_scope.py` |
| 4.3 工人入口「仓库扫码作业」 | HR | 已完成 | `backend/routers/wms_links.py`（`GET /api/v1/wms-links/mine` 只列今天能进的仓，不带登录链接；点的时候才 `POST /api/v1/wms/instances/{id}/launch` 要一次性链接，两个回答都 `Cache-Control: no-store`）；`backend/services/wms_sso.py`（组长要有在职、带工号的员工档案才是 WMS 工人）；`frontend/src/pages/MyJobs.jsx`（卡片，点了才要链接）；`frontend/vite.config.js`（service worker 对这两个地址只走网络，不缓存）。测试：`backend/tests/test_warehouse_ops_ui.py`、`backend/tests/test_wms_access_scope.py`、`backend/tests/test_wms_phase2_fe_docs.py` |
| 4.4 HR 派工显示到 PDA | WMS | 已完成 | `wms/ext/hrsync.py`（`dispatch_view`：派了人的只给名单里的人看、置顶；`dispatch_refusal`；`worker_task_payload`：工人只拿到人数 `hr_team_size` 和「有没有我」`hr_mine`，拿不到同事的工号）；`wms/main.py`（任务列表和状态变更）；`wms/static/pda.html`（「HR 派工」「HR 作业」标签，「派给你和另外 N 人」）；`wms/static/sys.js`。测试：`wms/tests/test_roster_ui_r11b.py`、`wms/tests/test_hr_jobs_tasks.py`、`wms/tests/test_roster_ui_r11bfix.py` |
| 4.5 HR 建的作业变成 WMS 任务 | HR + WMS | 已完成（只用于 `labour`、`hub`） | HR：`backend/services/wms_downlink.py`（`hr_jobs` 只在模式 `labour` / `hub` 时带，`sends_hr_jobs`）；`backend/routers/work_jobs.py`（`_ingest_hr_job`：`hr:` 引用只认本仓配对的、模式对的 WMS，别的来源只记「找不到」，其余照常处理）。WMS：`wms/ext/hrsync.py`（`apply_hr_jobs`：建或更新任务；HR 关了、还没开工的取消，已开工的保留并标「HR 已关闭」）；`wms/ext/hrjobs.py`（按原来的 `hr:` 引用回推）。测试：`backend/tests/test_wms_hr_jobs.py`、`wms/tests/test_hr_jobs_tasks.py`、`wms/tests/test_roster_ui_r11bfix.py` |
| 4.6 按仓总览 | HR | 已完成 | `backend/routers/warehouses.py`（`GET /api/v1/warehouses/{code}/overview`，按查看人的仓库范围）；`frontend/src/pages/WarehouseOps.jsx`（总览抽屉）。测试：`backend/tests/test_warehouse_overview_tree.py`、`backend/tests/test_warehouse_ops_ui.py` |
| 4.7 「仓库作业」菜单 | HR | 已完成 | `backend/routers/warehouses.py`（`GET /api/v1/warehouses/tree`）；`frontend/src/pages/WarehouseOps.jsx`（甲方 → 片区 → 仓、状态灯、进入；名单开关关着时显示「人员名单同步未开启」和去设置的按钮）；`frontend/src/router/index.jsx`、`frontend/src/App.jsx`、`frontend/src/services/entrances.js`；`frontend/src/pages/RelationNetwork.jsx`（按片区、甲方筛选）；`frontend/src/pages/DeliverySetup.jsx`。测试：`backend/tests/test_warehouse_ops_ui.py`、`backend/tests/test_warehouse_overview_tree.py`、`backend/tests/test_wms_phase2_fe_docs.py` |

人员名单开关（6.6、6.7）：
- **在哪里**：HR「系统设置 › 客户仓 WMS：人员名单同步」（只有 admin 能改，运营总监能看）。「仓库作业」页在开关关着时显示「人员名单同步未开启」。
- **关着（默认）**：下发快照里没有名单，WMS 照阶段 1 的做法在工人第一次从 HR 进入时建号；HR 收回权限时照常停用。
- **打开**：要勾「已更新处理活动记录（VVT）」「已告知员工」两项，后端也查（少一项回 422，什么都不改）；谁、什么时候打开和确认都记下。草稿：`docs/人员名单下发_处理活动记录与员工告知.md`。
- **关掉**：不用确认；WMS 下一轮同步起不再按名单建号、停号，已建的账号保留。WMS 那边另有总开关 `WMS_ROSTER_SYNC=0`。

还没做（阶段 2 范围内，老实说）：
- **数据保护。** 处理活动记录条目和员工告知还是草稿：法律依据、删除期限、要不要 DPIA、有没有 Betriebsrat 都要数据保护顾问确认（6.6）。开关打开之前做完。
- **WMS 账号行的删除期限。** 名单停用的账号一直保留，删除或假名化期限定了以后要补定期任务。
- **组长角色。** 组长在 WMS 里仍是 worker（用 PDA），后台派活的「组长」角色以后再加（2.4）。
- **PDA 派工只覆盖普通任务和退货任务**；波次、入库、增值服务以后再做（4.4）。
- **「进入客户门户」按钮**（4.7 最后一条）：甲方账号现在调不到 WMS 授权接口，`/client-bi` 上先不加。
- **上线。** 同阶段 1：部署共享 WMS 之后才能在真实仓里验收第 7 节的阶段 2 各步。

### 4.1 人员名单：按仓自动建号（L）

- **HR 下发名单。** 在 `build_snapshot`（`backend/services/wms_downlink.py:324`）的快照里加一段 `roster`。名单和资质快照用**同一条规则**（`qualification.py:345-356`）。每人一条：工号、显示名（按 1.4 第 5 条的设置）、`hr_user_id`（有 HR 账号的人才有）。没有地址、证件、工资。
- **WMS 按名单建号**（`wms/ext/hrsync.py` 拉到快照之后）：
  - 账号的键是（仓，工号）。密码随机生成，`managed_by='hr_roster'`，用密码登录一律拒绝。
  - 本地已有同一工号、没有 `hr_user_id` 的工人账号 → 直接接管，不再另建。现在会建出重复账号（`wms/ext/sso.py:83`）。
  - 快照过期（超过 6 小时）→ 不停用任何人，只告警。这样 HR 宕机时不会把所有人都停掉。
  - 本地 admin 账号从不动。
- **WMS 单点登录**（`wms/ext/sso.py:83-95`）：先按 `hr_user_id` 找账号，找不到再按（仓，工号）找名单账号，找到就合并。工人角色：快照是新的、而这个人不在名单里 → 拒绝登录。不再每次登录都强制设 `active=True`（`sso.py:93`）。
- 客户门户里不显示工人姓名。

### 4.2 驻场结束就停用

- 名单里没有他了（驻场结束、家仓改了、离职）→ 下一轮同步（约 1 分钟）停用他的 WMS 账号，正在用的会话下一次请求就被拒。
- 阶段 1 起，任命变更、HR 账号修改和停用、驻场结束、改家仓都会调 WMS 的 `/api/v2/sso/revoke`，停用这个人从 HR 单点登录建出的 WMS 账号（3.c）。名单同步要补的是：名单预先建出的账号也跟着名单停用，而且下一次单点登录不再自动把它启用（`sso.py:93`）。

### 4.3 工人入口「仓库扫码作业」

- 新接口 `GET /api/v1/wms-links/mine`，返回这个人今天能进的仓（规则同 3.c）。
- 手机门户「我的作业」（`frontend/src/pages/MyJobs.jsx`）顶部加「仓库扫码作业」卡片，点了直接进今天所在仓的 PDA。

### 4.4 HR 派工显示到 PDA（M）

- 改 WMS 任务列表（`wms/main.py:1837-1849`）对工人的显示：算出任务的上推引用（复用 `wms/ext/hrjobs.py:215-252` 的逻辑），去快照的派工名单里找。
- 有派工名单 → 只给名单里的人看，置顶，标「HR 派工」。名单为空 → 和现在一样，大家都能看到。
- 先覆盖普通任务和退货任务的列表；波次、入库、增值服务以后再做。

### 4.5 HR 建的作业变成 WMS 任务（M，只用于 `labour` 和 `hub` 模式）

- 下发快照加一段 `hr_jobs`：本仓在 HR 里建的、还没关闭的作业，带作业号、标题、工作包、人员（工号）。
- WMS 据此建或更新任务，`external_ref = hr:{作业号}`。HR 那边关闭了、这边还没开工的 → 取消。
- WMS 上推时，HR 认出 `hr:` 开头的引用，就更新原来那条作业，不新建（`backend/routers/work_jobs.py:662` 起）。

### 4.6 按仓总览（S）

- 新接口 `GET /api/v1/warehouses/{code}/overview`：WMS 状态（模式、是否 HR 托管、最后一次拉取的时间和版本）、未完成的 WMS 作业和 HR 作业、今天驻场的人、家仓人员、今天已打卡的人。
- 用 `require_site_scope`（`access.py:380`）限制查看范围。内容都是现有数据的汇总。

### 4.7 「仓库作业」菜单（M）

- 新页面，菜单名「仓库作业」（`frontend/src/router/index.jsx`），带流程块。给这些角色：admin、运营总监、区域经理、仓库经理、mgr、wh、组长。
- 页面是一棵树：**甲方 → 片区 → 仓**。
  - 甲方下面的仓来自甲方-仓库关联；共用现场在每个甲方下面都出现。
  - 片区是仓的 `zone`。
  - 最后一组是「自营 / 未挂甲方」。
- 每一行显示：模式标签；WMS 状态灯（绿 = 10 分钟内拉过快照，黄 = 已过期，灰 = 没开通，红 = 同步出错）；今天的人数、未完成的作业数；按钮：进入 WMS 后台、PDA、现场派工（带上仓库过滤）、总览（4.6）。
- 后端接口挂在仓库路由下，用 `warehouse_scope_query` 限制范围；不叫 `warehouse-groups/tree`。
- 关系网（`frontend/src/pages/RelationNetwork.jsx`）加按片区、按甲方的分组和筛选，再加一个跳到「① 甲方 × 仓库」去编辑的入口。
- 「客户仓 WMS」（`WmsLinks.jsx`）降为 admin 的高级设置。菜单里给 worker 和 client 的入口本来就打不开，去掉（`router/index.jsx:27`）。甲方账号如果有 client 授权，在 `/client-bi` 加一个「进入客户门户」按钮。

### 4.8 把 WMS 挂到 HR 的同一个域名下（以后再说，现在不做）

技术上能做到，但现在不值得。
- **挂在 `/wms/` 路径下，要全部改成相对路径。** WMS 前端约 400 处写死了 `/api/...` 和 `/static/...`，跳转写死了 `/pda`、`/console`、`/oms`（`wms/static/v2.js:15-19`、`wms/static/home.html:20`）。service worker 的作用域是 `/`，会和 HR 自己的 `/sw.js` 以及兜底路由（`backend/main.py:349`）冲突。
- **把 WMS 放进 HR 的进程里更不行：** 一导入就建表、种数据，缺密钥直接报错（`wms/main.py:65-74`）；模块名 `main`、`ext` 会冲突；两边读同一个 `DATABASE_URL`；挂载的子应用不会运行自己的后台循环，发件箱和同步都会停。
- **要"一个系统"的感觉，用子域名加单点登录就够了**：HR 用 `hr.<公司域名>`，WMS 用 `wms.<公司域名>`，不用改代码。

验收（阶段 2）：
- 名单：应用名单 → 建出 N 个账号，再应用一次没有变化；名单少了一人 → 他的账号停用，本地 admin 不受影响；同一工号的本地账号被接管，不重复；名单账号用密码登录被拒；快照过期 → 不停用任何人。
- 名单里只有"名 + 姓首字母"或只有工号（按设置）；客户门户看不到工人姓名。
- 派工：任务派给 A → A 的 PDA 上看到这条任务，标「HR 派工」，B 看不到；没派人 → 两人都能看到。
- HR 建的作业：同步一轮后 WMS 里有对应任务，再同步一轮不重复；WMS 里完成 → HR 原作业变成完成，没有多出一条；HR 关闭一条还没开工的作业 → WMS 任务被取消。
- 总览和菜单：别的仓的经理查总览 → 403；仓库经理只看到自己范围内的甲方、片区和仓；共用现场在两个甲方下面都出现。

## 5. 阶段 3：价格和甲方的仓收成一份

全部未开始。价格的完整设计见 `docs/WMS作业中枢与仓库方系统对接方案.md` P0-7 下面的「价格模型：合同价 + 工作包例外」。

### 5.1 合同级价格（只做客户应收）

- 一个价格模型，两级：合同价（框架价）+ 工作包价（现场例外）。用同一张价格表 `WorkPackageRate`，加一列 `customer_contract_id`，不另建表。
- 账单的解析顺序：工作包价 → 合同价 → 迁移期间旧价兜底并警告 → 没有价就不计入并警告。宁可少收、不多收。
- 不建仓群价目表，"仓库专属价"不再是一级价格。

### 5.2 旧价格走建议单迁移

- **仓库价**（`Warehouse.rate_*`，「仓库价格配置」）：系统按合同生成价格建议单。合同下各仓时价相同 → 建议一条合同价；不同 → 每个工作包各建议一条。柜价按作业代码对应（`_container_rate_code`，`backend/routers/finance.py:1155-1158`）。已经有工作包价的跳过。
- 财务点「采用」才生效，调用现有的新建价格接口（`backend/routers/delivery.py:815`），版本和审计照常记录；生效日 = 采用当天，不往回算，以前的账单不变。
- 共用现场（如 QA2、QA3）原来两家甲方是同一个仓库价，要各自分别确认。
- **作业类型单价** `OperationType.client_rate`：是全局价，没法自动归到某份合同。列一张清单，由财务手工录成合同价或工作包价，之后隐藏这个字段。员工计件价 `piece_rate` 保留。

### 5.3 账单的甲方仓范围改读甲方-仓库关联

- 现在账单草稿只读 `Customer.warehouse_codes`（逗号分隔的字符串，`backend/models/finance.py:99`；读的地方 `backend/routers/finance.py:1902`，共用现场归属 `:1195-1214`）。编辑时不同步到关联表（`finance.py:935-940`），只在启动时从字符串单向回填（`backend/database.py:614-643`）。
- 改成以甲方-仓库关联为唯一来源；「财务 › 客户」的「关联仓库」（`frontend/src/pages/Finance.jsx:798`）改成只读，编辑去「① 甲方 × 仓库」。
- 这一步会改变账单草稿从哪些仓取数，单独上线，补账单测试。

### 5.4 退役旧价格字段

观察一个账期，账单里不再出现"旧价格来源"警告后：先隐藏界面、接口改只读，最后删列、删兜底代码。要删的是：`Warehouse.rate_*` 六列和 `client_settlement_type`；`OperationType.client_rate`；账单里的三段兜底（`finance.py:1567-1585`、`1651-1656`、`1764-1776`）。仓库页的「结算价格」区块一起删。

## 6. 迁移和风险

### 6.1 现有实例和老部署

- 现有实例全部保留，标成「手工对接」，对接码照常能用。
- 上线后列一张检查清单：仓库代码为空的实例（3.c 之后普通人进不去了）；同一个仓有多个实例的；slug 不等于代码的（不改，保留原 slug）。
- **接管老实例**，三步：
  1. IT 在那套 WMS 上设好 `WMS_PLATFORM_KEY`。
  2. 在 HR「客户仓 WMS › WMS 部署」登记那套 WMS，「测试连接」通过后，在仓库页点「开通 WMS」：同一套 WMS 上的手工登记改成 HR 托管。WMS 回 409「手工建的」→ 页面说明后果，确认后带 `adopt` 接管。钥匙两边一次写好（推送密钥换新的），WMS 里原来粘贴的对接码作废。
  3. 之后不再显示对接码按钮。
- **多套 WMS 部署。** 现在每个仓一套的，可以继续这样跑。合并到共享部署要搬数据，不在本方案范围内，要做的话另行评估。
- **本地账号。** 阶段 2 按工号接管。同一个仓里同一工号有多个账号的，列进检查清单，人工处理。

### 6.2 平台密钥

- 拿到它就能建仓、换钥匙。它只放在 WMS 的环境变量和 HR 的加密登记（`WmsDeployment`）里，HR 的接口只显示末 4 位，日志里也没有。
- HR 的 `WMS_LINK_KEY` 或 `JWT_SECRET` 必须固定不变，否则解不开加密的密钥（`backend/services/wms_sso.py:33-35`）。
- 一旦泄露：两边同时换新的平台密钥（WMS 的环境变量 `WMS_PLATFORM_KEY`，和 HR「WMS 部署」里那一条的平台密钥），「测试连接」通过后，对所有 HR 托管的仓各点一次「同步并更换密钥」（只点「同步」不换钥匙）。拿到平台密钥的人可能已经给某个仓写进了自己的钥匙，所以每个仓的推送密钥和单点登录密钥都要换。

### 6.3 共享部署的隔离（三处做了两处；第二家甲方进同一套 WMS 之前必须做完）

- **已做。** AI 供应商配置原来没有按仓区分（`wms/ext/models.py:874-897`），任何一个仓的 admin 都能改所有仓的配置。现在按仓分开（`wms/ext/ai_admin.py`）：部署默认值只有指定的那个仓（`WMS_AI_DEFAULT_TENANT`）的 admin 能改，别的仓只能改自己的；仓自己填的地址只能配它自己的密钥、只能是公网 https 地址，部署级的密钥不会发到仓管理员填的地址。
- **已做。** 没钉 slug 时，登录页原来用"第一个已配对的仓"（`wms/main.py:1174-1178`）。现在登录页按地址里的 `?slug=` 只给这个仓的 HR 链接；没有 slug 时只用 `WMS_HR_URL`，不露任何一个仓的。
- **没做。** `HR_JOBS_URL` 和 `WMS_SSO_SECRET` 仍是整个部署共用的变量（`wms/ext/hrjobs.py:71-79`、`wms/ext/sso.py:42`），共享部署里必须留空（已写进 `wms/README.md`）。HR 托管的仓都有自己的单点登录密钥，不会用到 `WMS_SSO_SECRET`；但 `HR_JOBS_URL` 设了，所有仓的作业都推到同一个地址。启动时有多个仓又设了这两个变量的警告还没加。
- 在最后这一处补完之前，共享部署里只放我们自己的仓，不放第二家甲方。

### 6.4 甲方关联收敛（阶段 3 的第一步）

- 取甲方-仓库关联和 `Customer.warehouse_codes` 的并集补齐关联表；只在一边出现的，列给财务确认，系统不自动删。
- 确认完才切账单的取数范围（5.3）。

### 6.5 价格迁移（阶段 3）

- 按 5.2 走建议单，不自动生效；以前的账单不变。
- 迁移期间旧价只在既没有工作包价也没有合同价时兜底，而且每次都在草稿里警告。

### 6.6 数据保护

- 平台开通接口不传人员数据（2.6）。
- 阶段 2 的人员名单是一条新的数据流（工号、短名、HR 账号号、角色），开关默认关。上线前更新处理活动记录，并告知员工；草稿（处理活动记录条目，中文和德文的员工告知）在 `docs/人员名单下发_处理活动记录与员工告知.md`，需数据保护顾问确认。做完以后，管理员在「系统设置 › 客户仓 WMS：人员名单同步」勾两项确认才能打开。

### 6.7 回滚

- 全部是新增的列和接口，不删也不改老列（阶段 3 删旧价格字段除外，那一步有自己的观察期）。
- WMS 去掉 `WMS_PLATFORM_KEY`，平台接口就关闭了（404）。
- HR 没登记（或停用了）WMS 部署，开通按钮就不出现；手工对接照常。
- 甲方 ∩ 片区任命不建，就和现在一样。
- 阶段 2 的名单同步有开关：HR「系统设置 › 客户仓 WMS：人员名单同步」（默认关），WMS 另有 `WMS_ROSTER_SYNC=0`。关掉以后，WMS 不再按名单建号和停号，已经建的账号保留。

## 7. 验收：一条完整的线

用测试库和一套本地 WMS 跑通，每一步都写进自动测试（HR 用假的 WMS 接口，WMS 仿照 `wms/tests/hr_jobs_scenario.py` 写同类场景）。

**阶段 1：**
1. 在 HR「仓库」页新建仓库 `DTM9`，片区「鲁尔东」，模式 `hub`。在「客户合同与工作包 › ① 甲方 × 仓库」把 DTM9 关联到 Amazon。→ 任命「Amazon ∩ 鲁尔东」的区域经理能看到 DTM9；任命「Amazon ∩ 南部」的看不到。
2. 在仓库页点「开通 WMS」。→ WMS 里出现仓 `dtm9`（HR 托管、模式 hub、库位已预置）；HR 里有了 HR 托管的实例；一分钟内 WMS 拉到快照。全程不用复制粘贴任何东西。
3. 在 DTM9 建一个工作包，把工人 1043（家仓是别的仓）驻场安排到这个工作包，今天生效。→ 1043 能从 HR 进 `dtm9` 的 PDA；别的仓的工人 1050 进不去（403）。
4. 1043 在 PDA 上完成一件计件作业。→ HR 里出现一条待确认的计件记录，不再丢失。
5. 驻场截止日改成昨天。→ 1043 再从 HR 进 `dtm9` 被拒。WMS 里一条作业日期在驻场结束之后的计件记录（测试里直接造一条）推到 HR 时被拒，WMS 发件箱里这一条是「卡住」并写着「HR 拒收：原因」，不是「已发送」。
6. 仓库停用，点「停用 WMS」。→ WMS 仓停用，登录、单点登录和已打开的会话都被拒，数据保留；再点「重新开通 WMS」→ 同一个仓恢复。

**阶段 2 加上：**
7. 管理员确认两项、打开「人员名单同步」（默认关；关着时快照里没有名单，这一步和第 11 步按阶段 1 的做法走）。下一轮同步后，WMS 里预先有 1043 的账号（显示名「Ahmed K.」或只有工号，按设置），1050 没有；客户门户里看不到工人姓名。
8. 1043 在手机门户「我的作业」点「仓库扫码作业」。→ 直接进入 `dtm9` 的 PDA。
9. WMS 收到一张甲方工单，放行成任务。→ 一分钟内，HR「现场派工」的 DTM9 下出现这条作业。调度员派给 1043 → 1043 的 PDA 上这条任务置顶，标「HR 派工」；另一个工人看不到它，硬要做会被拦住（not_dispatched）。
10. HR 建一条本仓作业，派给 1043。→ WMS 里出现一条 `hr:` 开头的任务；完成后，回到同一条 HR 作业上。
11. 驻场安排结束。→ 下一轮同步时，1043 的 WMS 账号被停用；正在用的会话，下一次请求就被拒。
12. 「仓库作业」页：Amazon → 鲁尔东 → DTM9。DTM9 如果也关联了 TEMU，TEMU 下面也出现 DTM9。

## 附：开一个仓，前后对比

**现在**，约 25 步，其中 7 处要在两个系统之间复制粘贴：
1. HR 主数据：建仓库 → 在财务客户的仓库字符串里加仓 → 建甲方-仓库关联 → 合同 → 工作包 → 在两个地方安排人员。
2. WMS 部署：新建 WMS 服务 → 新建数据库 → 生成两个密钥 → 设 slug → 初始化管理员 → 配域名 → 部署 → 删掉初始化用的变量。
3. HR 登记：登记实例（抄地址、抄 slug、编一个假密钥）→ 生成对接码。
4. WMS 配对：登录 WMS，粘贴对接码。
5. 收尾：配外部系统 → 工单映射 → 人员授权 → 工人账号 → 检查。

**阶段 1 之后**（IT 一次性：部署一套共享 WMS 并设 `WMS_PLATFORM_KEY`，在 HR「客户仓 WMS › WMS 部署」登记它）：
1. 在 HR「仓库」页建仓库：代码、名称、片区、公司线、WMS 模式。
2. 在「① 甲方 × 仓库」把它关联到甲方（自营仓不用）；建合同、工作包，安排人。
3. 点「开通 WMS」。

财务客户上的仓库字符串在阶段 3 之前还要照旧维护（账单还读它，5.3）。外部系统和工单映射仍然要按每家甲方来配，这是业务配置，不是系统对接。
