# Partner Warehouse WMS Template

This is the reusable baseline for partner-warehouse WMS operations. The default is one shared multi-warehouse deployment managed from HR: each partner warehouse is a tenant that HR opens, syncs and stops through the platform API (`WMS_PLATFORM_KEY`), with its own administrator, clients, workers, inventory and HR / ERP keys, and every query filtered by tenant. A single-warehouse deployment (its own service, PostgreSQL database, secrets and domain, pinned with `WMS_INSTANCE_SLUG`) is set up only when a client contract requires it; HR can manage it the same way.

## Product shape

- **Warehouse operations portal:** warehouse admin configures clients, workers, labels, integrations and the operation profile.
- **Client portal:** each client can see only its own orders/tasks, inventory, operation events and exceptions.
- **Worker terminal:** mobile-first work queue for accepting a task, starting it, scanning, reporting an exception and completing it.
- **ERP/CRM connection:** ERP issues warehouse tasks through the integration API; WMS records execution and sends operation events through the retryable outbox.

## Standard workflow backbone

All business lines use the same task lifecycle. A partner can enable or tailor a workflow profile without changing the shared identity, inventory ledger, audit trail or integration contract.

| Workflow | Standard stages | Configuration/customization points |
|---|---|---|
| Inbound | ERP ASN/task → arrival/check-in → receipt/count → discrepancy hold → label → putaway → close | carton vs each receipt, required scans, QC sampling, photos, putaway strategy |
| Outbound | ERP order/task → stock reserve → wave/pick → verify/pack → carrier sort → load scan → dispatch | one-piece/FBA/Temu/TikTok/SHEIN rules, cut-off, wave size, label templates, carrier routing |
| Returns | notice/claim → receive → identify owner → condition grade → restock/hold/dispose → close | FBA return stock, relabel, repair, photo evidence, fee rules |
| Transfer / fast turn | transfer task → source pick → manifest/seal → in-transit → destination receipt → reconcile | cross-dock vs storage, pallet/carton handling, destination-specific labels |
| Inventory control | bin/SKU/LPN ledger → cycle-count task → variance enters flow pool → recount/review → confirmed submission updates client book stock | ABC frequency, blind count, tolerances, approval threshold |
| Yard / dock | appointment → vehicle check-in → dock assignment → unload/load → release → departure | slot capacity, dock map, detention rules, carrier and vehicle fields |
| Value-added work | service task → labor/material scans → quality check → client confirmation → fee event | relabel, repack, assembly, photos, measured labor and charge codes |

## Task contract

Shenyi ERP sends only a minimal, idempotent work instruction to `POST /api/v1/integrations/erp/tasks`, using the warehouse-scoped API key and tenant slug: opaque task token, work category, priority/due window and any agreed labor estimate or SOP version. It must not include a customer, order, SKU, stock, location, address, carrier or shipment record. The partner WMS joins the opaque task to its own client/order/inventory records locally. The WMS owns warehouse execution state; Shenyi ERP owns workforce, assignment, attendance and service-scope reporting.

The initial lifecycle is `released → accepted → in_progress → completed`. An active task may enter `exception`; a supervisor (warehouse admin) can return it to `in_progress` or cancel it; workers cannot cancel tasks. Worker acceptance binds the task to their ERP employee number. The ERP outbox contains only an opaque event ID, worker number, work date, generic operation code, work quantity/error count and warehouse worksite code. Task status and labor measures may be returned if configured. Inventory-changing scans remain separate events. Their quantity is exported as the bare work quantity: a `count` event carries the counted quantity and a `count_adjust` event the signed submitted adjustment, without SKU, client or bin identifiers. Free-text notes and evidence remain in the partner WMS.

## Count-variance flow pool

A count is an observation, not an inventory adjustment. If the physical count differs from the book quantity, the signed variance is added to a warehouse flow-pool record with the client, SKU, location, book quantity, counted quantity, source event and operator. The client's book stock remains unchanged while the item is `pending_review` or `ready_to_submit`.

A warehouse administrator reviews the evidence, may approve the recorded variance or a corrected amount with a reason, and then explicitly submits it. Only submission posts the adjustment to client inventory (SKU balance and lot/bin balances) and creates the ERP `count_adjust` event carrying the signed adjustment quantity. Submission is refused if the book quantity changed since the count; reject and recount instead. A second variance for the same SKU/bin cannot be opened while one is pending. Rejected items never change stock. A repeated submission is blocked, and an adjustment that would make stock negative is rejected. Client portal users can see only their own variance records and cannot approve or submit them.

## Isolation rules

1. Each partner warehouse is its own tenant; on the shared deployment every query is filtered by tenant, and a warehouse gets a separately provisioned deployment and database only when its client contract requires it.
2. Inside that warehouse, every business record carries both warehouse and client ownership where applicable.
3. Client portal reads are filtered by the authenticated client's code; client users cannot create warehouse operations.
4. Workers see unassigned tasks and tasks assigned to their employee number; they cannot take another worker's assigned task.
5. ERP credentials are warehouse-specific. Integration requests must include the instance tenant slug and a valid warehouse key.
6. Partner-specific credentials, marketplace rules and label templates are configured per instance, not placed in shared source code.

## Template versus customization

**Always shared:** tenant boundary, users/roles, task lifecycle, inventory audit trail, event idempotency, API versioning, client isolation, error/retry queue and standard dashboard.

**Per partner configuration:** warehouse/client codes, language/timezone, warehouse locations, barcode formats, enabled workflow modules, scan requirements, SLA/cut-off calendar, label templates, carrier accounts and operation codes.

**Custom adapter or extension:** marketplace-specific order mapping, non-standard carton/pallet processes, external carrier/yard systems, customer-specific billing and unusual approval flows. Keep these behind versioned adapters or explicit settings; do not fork the common workflow for every warehouse.

## Current implementation boundary

The template currently includes per-instance tenant pinning, isolated admin/client/worker roles, SKU and dated lot inventory, stock/pick bin setup, location capacities and priorities, putaway recommendations, FIFO replenishment and allocation, sequenced pick paths, wave picking, an initial OMS order lifecycle, scan events, ZPL item labels, ERP event outbox, task intake, task status transitions, count-variance flow pool and a task center in the web UI. It is not yet a full-featured commercial WMS: OMS marketplace imports and credentials, detailed carton/LPN/pallet inventory, configurable workflow profiles, appointment scheduling, carrier label purchasing, marketplace-specific packing validation and optimized multi-wave batching remain follow-on modules.

## Research basis

The workflow choices follow the public product materials and help documents for [易仓 WMS](https://www.eccang.com/wms.html) and [领星 WMS](https://www.xlwms.com/help/). 易仓公开列出一件代发、退货换标、中转转运、云仓多货主、B2B整托整柜和工单服务，并介绍PDA库位作业与波次拣货。领星帮助文档展示由 OMS 发起任务、WMS 执行入库/出库/退件/转运/工单，以及PDA收货、上架、波次拣货和退件处理。此模板借鉴的是这些作业边界和流程，不复刻其专有实现。
