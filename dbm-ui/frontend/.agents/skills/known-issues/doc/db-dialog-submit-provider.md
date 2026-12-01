# DbDialog 默认确定按钮找不到弹窗内容的 submit

- **命中**：新增或修改 `DbDialog` 弹窗，使用 `show-footer` 默认确定按钮，且提交逻辑写在「按钮与 DbDialog 同一组件」的 `defineExpose({ submit })` 里；或用户反馈「点击确定/写入全部行无效果、弹窗直接关闭」
- **为什么**：`DbDialog` 的 `handleConfirm()` 通过 `useModelProvider()` 在**自身子组件树**里找暴露 `submit` 的组件；按钮和 `DbDialog` 写在同一组件时，`submit` 暴露在该组件自身而不是 DbDialog 的后代，找不到就调用空 `Promise.resolve()` 并关闭弹窗，结果像没生效
- **改成**：按 `src/views/db-manage/common/batch-input/Index.vue` 的写法，弹窗组件自写 `#footer`，确定按钮直接调本组件 `handleConfirm()`；提交里 `emits('change', ...)`、`markChanged()`、`eventBus.emit('editable-table-validate')`、清空输入、`isShow = false`。只有把提交内容拆成独立子组件放进 `DbDialog` 默认插槽时，才用 `defineExpose({ submit })`
- **不要**：不要把 `defineExpose({ submit })` 写在同时渲染 `DbDialog` 的组件上；不要为了让默认确定生效把按钮/弹窗硬拆两层而 self-managed 已经够用
- **存量**：`rg -n "show-footer" src/views/db-manage` 可列出复用默认 footer 的弹窗，逐个确认 submit 是否在其子树中
- **核实**：2026-12-01
