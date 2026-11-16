# model getter 不能调用依赖 Vue setup 上下文的 API

- **命中**：`rg -n 'useI18n|inject\(|getCurrentInstance|useRouter|useRoute|useStore' src/services/model src/services/source -g '*.ts'`；或在 model 的 getter / 方法里写 `const { t } = useI18n()`
- **为什么**：model 实例由响应数据构造，getter 常在计算属性、模板渲染或普通异步流程中求值。Vue 的 composition API 必须在组件 setup 顶层同步调用，否则运行时报 `Must be called at the top of a setup function`，页面或侧滑会直接打不开。
- **改成**：model 只保留字段、状态值和纯数据推导；展示文案由消费它的 Vue 组件在 setup 顶层调用 `t()` 生成，再组装 `{ label, value }` 等视图结构。例如 getter 返回 `ExpireType[]`，组件内定义 `Record<ExpireType, string>` 标签表。
- **不要**：把 `useI18n()` 移进 getter、computed 或普通函数；也不要用全局 i18n 实例绕开组件上下文，避免语言切换与组件树脱节。
- **存量**：`rg -n 'useI18n|inject\(|getCurrentInstance|useRouter|useRoute|useStore' src/services/model src/services/source -g '*.ts'` 当前 0 命中；`src/services/model/ticket-flow-describe/TicketFlowDescribe.ts` 已改为返回状态值数组。
- **核实**：2026-12-03
