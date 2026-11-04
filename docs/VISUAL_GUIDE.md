# Diagrams and navigation (HR and WMS)

One line style everywhere: graphite lines, warm off-white, one brass accent. Red and amber appear only for trouble.
HR components: `frontend/src/components/viz` (+ `components/Flow.jsx`, org chart, relation network).
WMS helpers: `wms/static/viz.js` (+ `W.flow` in `v2.js`). The two `viz.css` files are kept in step.

## Which diagram for which question

| Question | Diagram | Where it is used |
|---|---|---|
| Is work moving right now? | 心电图 `Pulse` — a point every 10 min over 3 h; a flat line turns red | HR 实时作业看板 (people working per warehouse); WMS 实时作业看板 (scans per process) |
| Why is it going wrong? | 鱼骨图 `Fishbone` — the result is the head, each bone is a cause group; click to filter | HR 问题监控 (时效 / 人员 / 工时合规 / 数据); WMS 异常中心 (来货 / 库存 / 出库 / 快拆月台 / 退货 / 系统) |
| One step after another, where is it stuck? | 串联图 `Flow` — 断点 = stopped, 堵点 = most work waiting | WMS 入库 / 出库流程; HR 客户项目全流程, 工时单, 员工档案 |
| What do I do now in this process? | 流程块 `ProcessGuide` — the `Flow` plus 现在做什么 (the how-to of the step that is up), 怎么做 (every step), ✦ 问助手 | Every process page: 工资月, 现金账, 临时用工, 政策变更, 合规必须项 + 每个应急流程, 集团公司 / 内部结算, 甲方账单, 费用与票据, 结算, 部门流转 (+ each request), 客户合同与工作包, 用工需求, 招聘漏斗, 客户线索, 工程报价, 人才储备池, 推荐奖励, 工时记录, 三方核验, 排班 / Zeitkonto, 作业记录, 卸柜记录, 返佣, 供应商 |
| What waits for me today, across all channels? | 待办中心 — one `ProcessGuide` whose nodes are the channels (流转 / 工单 / 现场问题 / 合规 / 邮件 / 消息) with live counts, then one card per channel linking into the owning page | HR 待办中心 (sidebar badge = total) |
| Who takes it next? | 处理人下拉 `UserPicker` — searchable directory, chips, multi-select, only the roles of the next step | 部门流转 (approve / forward), 工单 处理人, 问题监控 交办, 合规提问 指定行政 |
| What runs side by side? | 并联图 `Parallel` — people on site → jobs at once → done | HR 现场派工 |
| Where does the whole go? | 环形分配图 `Ring` | HR 统计看板 (hours by operation, pause reasons); WMS 数据看板 (open orders by step) |
| What is big, what is small? | 拼接图 `Mosaic` — area = size, red / amber = trouble | HR 统计看板 (hours per warehouse); WMS 数据看板 (stock by client / zone) |
| What is there and where? | 脑图 `MindMap` | HR 应用中心 (switch 磁贴 / 脑图) |
| Who reports to whom? | 树图 | HR 组织架构图 |
| How do the systems connect? | 构架图 `Architecture` — layers with status dots | HR 集成管理 |
| Who works with whom? | 关系网 | HR 关系网 |
| Where is it physically? | Floor plans | WMS 库位架构图, 月台实时监控, 平面图 |

Rules: a page that is a process starts with one `ProcessGuide` (same block everywhere: title · 怎么做 · ✦ 问助手 · the flow · 现在做什么). States: done / cur / todo / bad (断点) / jam (堵点, the waiting node with the most work ≥ jamAt). Every diagram is clickable where it makes sense (filter the list below it, or open the page). A one-line hint says how to read it. Big-screen views never show names.

## Back and jump buttons

- Every page header: **← 返回**, then the breadcrumb **应用中心 › 分组 › 页面 (› 详情)**, then **▦** for the app center. There is no back button on the app center itself.
- ← 返回: a detail page goes up to its list (`/employees/12` → `/employees`); otherwise it goes one step back inside the app; with no history it goes to the app center.
- Clicking the group in the breadcrumb opens the app center at that group.
- WMS console: the same bar above every page. Browser back and forward work (the page is in the URL hash).
- Dialogs keep their own 关闭 / ×. Esc closes them, and they never navigate away.
- On a phone the header row is ☰ · ← · title · ▦.

## Scanning, site tablet, correcting, app

- **Scanning**: every field for a code has a camera button. In HR that is the 扫码 button; in the WMS (PDA, console) it is added to every field that says 扫. The camera uses the browser's own decoder or ZXing (also on iPhone). A scanner gun keeps working as a keyboard.
- **现场平板** (`/site-tablet`, menu 前端 › 现场平板), signed in with a site account:
  - **打卡**: a QR code that changes every 30 s, for phones; a badge scan for workers without a phone, recorded as 平板打卡.
  - **作业台**: scan one or more badges → tap the job → 开工 / 报数量 / 暂停（原因）/ 下工.
  - **看板**: the live board.
- **工牌** (现场派工 › 工牌):
  - Each worker gets a card with a QR of a random code (`SYB:XXXXX-XXXXX`, also printed for typing), never the employee number: an employee number can be guessed, a card has to be held.
  - The site tablet accepts only issued badges. A typed employee number is refused with "这是工号，不是工牌"; people without their card go through the leader's roll call.
  - Printing an existing badge keeps its code. 补发 issues a new code, so the old card stops working at once. 作废 stops a lost card before a new one is printed.
  - Badges stop working when the person leaves. Every issue, reissue and void is in the audit log.
  - Cards are credit-card size (85.6 × 54 mm), 10 per A4 sheet; print at actual size and laminate.
  - Workers see the same badge on their phone (我的作业 › 我的工牌), to show at the tablet.
- **One task system**: site jobs (`work_jobs`). The old 派发任务 (`worker_tasks`) is retired; its open offers move into jobs at start-up.
- **One quantity path**: quantities are entered on the job (worker phone, site tablet, or crew actions in 现场派工). The job's pay records are written when it closes.
- **Correcting at any time**:
  - In 现场平板 and in 现场派工 (including 已完成, last 14 days), every job has 更正: name, plan, done quantity, and each person's period and quantity, or deleting a period.
  - A reason is required; the before and after go to the audit log.
  - A finished job's pay records are updated in place, and the verification cases get a new revision.
  - Records that are already confirmed are corrected in 作业记录 (admin / manager).
- **Worker phone**: 4 tabs — 我的作业 (with QR clock-in; 定位打卡 as a fallback), 我的工时 (工时单 + 逐条核对), 工资条, 反馈组长.
- **As an app**:
  - HR installs as 神益工作台 and the WMS as Segen WMS, each with its own icon and a full-screen window.
  - Long-pressing the icon offers shortcuts (打卡, 现场平板, 看板 / PDA, 后台, 客户门户).
  - The 安装 App button appears where the browser allows installing; on iPhone it explains 分享 → 添加到主屏幕.
  - Logging out clears the offline copy of API answers, so a shared phone or tablet shows nothing of the previous person.
