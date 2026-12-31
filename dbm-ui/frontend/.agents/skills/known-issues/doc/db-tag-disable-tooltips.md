# DbTag 禁用黑色 tooltips 不要把主题改白

- **命中**：用户要求「不显示 DbTag 黑色 tooltips / 禁用内置黑色 tooltips」，或准备给 `v-bk-tooltips` 换 `theme: 'light'` 来规避 `DbTag` 溢出提示
- **为什么**：`DbTag` 内置溢出 `v-bk-tooltips` 默认深色，需求是禁用它；换浅色主题仍会弹出重复提示，与外层 `BkPopover` 冲突
- **改成**：`src/components/bkui-vue/tag/Index.vue` 增加 `disableTooltips?: boolean`（默认 `false`），`v-bk-tooltips` 的 `disabled: !overflowTips || disableTooltips`；在需要禁用内置提示的 `<DbTag>` 上传 `disable-tooltips`（布尔 prop 简写，不写 `:disable-tooltips="true"`）
- **不要**：给 `v-bk-tooltips` 加 `theme: 'light'` 或 `tooltipsTheme` 之类的主题开关来「变白」，也不要全局改 `DbTag` 默认禁用，其它调用方仍依赖溢出提示
- **存量**：`rg -n 'disable-tooltips' src` —— 仅 `src/views/resource-manage/spec/components/list/components/ModelColumn.vue`（11 处）
- **核实**：2026-12-31
