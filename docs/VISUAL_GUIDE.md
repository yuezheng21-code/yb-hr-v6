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
| What runs side by side? | 并联图 `Parallel` — people on site → jobs at once → done | HR 现场派工 |
| Where does the whole go? | 环形分配图 `Ring` | HR 统计看板 (hours by operation, pause reasons); WMS 数据看板 (open orders by step) |
| What is big, what is small? | 拼接图 `Mosaic` — area = size, red / amber = trouble | HR 统计看板 (hours per warehouse); WMS 数据看板 (stock by client / zone) |
| What is there and where? | 脑图 `MindMap` | HR 应用中心 (switch 磁贴 / 脑图) |
| Who reports to whom? | 树图 | HR 组织架构图 |
| How do the systems connect? | 构架图 `Architecture` — layers with status dots | HR 集成管理 |
| Who works with whom? | 关系网 | HR 关系网 |
| Where is it physically? | Floor plans | WMS 库位架构图, 月台实时监控, 平面图 |

Rules: every diagram is clickable where it makes sense (filter the list below it, or open the page). A one-line hint says how to read it. Big-screen views never show names.

## Back and jump buttons

- Every page header: **← 返回**, then the breadcrumb **应用中心 › 分组 › 页面 (› 详情)**, then **▦** for the app center. There is no back button on the app center itself.
- ← 返回: a detail page goes up to its list (`/employees/12` → `/employees`); otherwise it goes one step back inside the app; with no history it goes to the app center.
- Clicking the group in the breadcrumb opens the app center at that group.
- WMS console: the same bar above every page. Browser back and forward work (the page is in the URL hash).
- Dialogs keep their own 关闭 / ×. Esc closes them, and they never navigate away.
- On a phone the header row is ☰ · ← · title · ▦.
