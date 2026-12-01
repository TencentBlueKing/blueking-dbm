# 批量设置气泡在粘贴时立刻消失

- **命中**：修改 `src/views/db-manage/common/batch-edit-column-new/Index.vue` 或往它的默认插槽放 `BatchEditTagInput` / `DbTagInput` / `BkInput textarea`，且用户反馈「粘贴后统一设置弹层消失」
- **为什么**：气泡内容通过 `appendTo: () => document.body` 挂到 body，`trigger: 'click'` 的 tippy 会把插槽内产生的 click / paste 相关冒泡当成外部交互，粘贴批量值时弹层被收起，用户还没点确认内容就不可见了
- **改成**：在 `BatchEditColumn` 的气泡内容根节点 `popRef` 同时写 `@click.stop=""` 和 `@paste.stop=""`，阻止插槽内的点击与粘贴事件冒到 document。不要只改 `DbNameColumn` 或把 `hideOnClick` 当根因反复调整
- **不要**：不要为单个 `DbNameColumn` 复制一份 `BatchEditColumn`；不要给 `DbTagInput` 的 `handlePaste` 去掉 `preventDefault()`，它负责阻止浏览器把粘贴文本直接写进 input
- **存量**：`rg -n "batch-edit-column-new|BatchEditTagInput" src/views/db-manage` 可列出所有复用该气泡的列组件
- **核实**：2026-12-01
