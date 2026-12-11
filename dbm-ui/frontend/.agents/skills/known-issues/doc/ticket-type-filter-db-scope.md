# 已限定 DB 的单据类型筛选不再级联选择 DB

- **命中**：新增或修改 DB 页签下的单据类型搜索项，或 `rg -n 'getTicketGroupTypes|multiple-cascader|MultCascader' src/views/ticket-center src/views/task-history` 命中后，读取对应页面确认存在 `DbTab` / `DbTabForBiz` 或明确的单一 DB 查询范围。
- **为什么**：DB 页签已经限定查询范围，再展示 DB → 单据类型级联会重复选择，并允许选择当前页面不可能出现的单据类型。
- **改成**：使用 `type: 'multiple'`，搜索项 `id: 'ticket_type__in'`；从 `getTicketGroupTypes()` 返回值中取 `data.find((item) => item.value === dbType)?.children ?? []`，直接使用子项的 `label` / `value`，不拼接 `db_type#` 或 `ticket_type__in#`。通过 getter 获取当前页签，搜索控件加 `:key="dbType"` 隔离切换前的候选与编辑状态，并保留页面已有切换清空筛选逻辑。多选结果仍为逗号分隔字符串。
- **不要**：不修改公共搜索组件使所有级联扁平化；业务范围、单据状态等非 DB 页签不算限定 DB。跨 DB 的单据列表和任务历史保留级联。
- **存量**：`rg -n 'getTicketGroupTypes|multiple-cascader' src/views/ticket-center src/views/task-history`。已调整 `src/views/ticket-center/ticket-flow-settings/hooks/use-search-select.ts` 与 `src/views/ticket-center/ticket-flow-global-settings/hooks/use-search-select.ts`；保留跨 DB 的 `src/views/ticket-center/common/hooks/use-search-select.ts`、`src/views/ticket-center/common/ticket-table/use-table-filter.ts`、`src/views/task-history/list/Index.vue`、`src/views/task-history/list/use-table-filter.ts`。
- **核实**：2026-12-15。已读取上述配置、业务/全局审批页以及公共搜索 hook 的所有页面调用方，核对差异与筛选键；未执行类型检查、lint 或运行时验证。
