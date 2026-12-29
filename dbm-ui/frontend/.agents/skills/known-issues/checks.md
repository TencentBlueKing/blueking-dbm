# 检查项索引

改 `src/` 下文件前扫一遍本表。A 类按代码特征判断，B 类先看路径前缀，路径对不上直接跳过。

**扫完必须在回复里写一行**：`known-issues: 已扫，命中 N 条`（N 为 0 也要写）。不写等于没扫。

- A 类命中在**本次已经碰到的代码**里 → 直接修掉，回复里说明
- A 类命中在同文件其它位置、或其它文件 → 只报告，不动手
- B 类一律只报告，不动手

## A 类：命中即修

- [表头筛选优先使用 TableColumn filter](doc/filter-panel-fork.md) —— 新增或修改 `TableColumn` 筛选，却在 `#title`
  中自写筛选弹层及「查询 / 清空 / 取消」底栏；统一使用 `filter.component` 和
  `showConfirmAndReset: true`，IP、枚举、组合字段与范围输入分别复用面板或薄适配，保留原查询契约，不因复杂字段保留自定义标题槽。
- [已限定 DB 的单据类型筛选不再级联选择 DB](doc/ticket-type-filter-db-scope.md) —— 新增或修改 `DbTab` / `DbTabForBiz`
  页签下或单一 DB 查询范围内的单据类型搜索项，仍使用 `multiple-cascader` / `MultCascader` 展示 DB
  → 单据类型；跨 DB 搜索保留级联。
- [model getter 不能调用依赖 Vue setup 上下文的 API](doc/model-getter-no-setup-api.md) —— 新增或修改
  `src/services/model/**`、`src/services/source/**` 的 `.ts`，并写 `useI18n` / `inject` / `getCurrentInstance` /
  `useRouter` / `useRoute` / `useStore`
- [实例导出使用主机 ID，不是实例 ID](doc/instance-export-host-ids.md) —— 新增或修改 `DropdownExportExcel` 的
  `export-type="instance"`，且 `:ids` 来自取 `item.id` 的 `selectedIdList`；应使用公共选择 hook 的 `selectedHostIdList`
- [下拉框创建与跳转动作放扩展插槽，不作为选项](doc/select-action-extension.md) ——
  Select 中新增添加 / 新建 / 跳转动作，或用特殊选项值和 change 回调触发操作
- [同族工具箱单据复用入口，不重复展示子方式](doc/toolbox-sibling-entry.md) —— 新增工具箱单据，同族页面已有方式切换且
  `toolboxMenuList.ts` 已有代表入口和 `bind`
- [单据详情与提单入口对齐并复用同族展示](doc/ticket-detail-entry-alignment.md) —— 新增或修改
  `ticket-center/common/ticket-detail/components/task-info/com-factory/**`，涉及 `backupinfo` 或目标规格展示
- [validate 失败走 reject，不 resolve `false`](doc/validate-failure-contract.md) —— 用到 `DbForm` / `EditableTable` 的
  `.validate()`，且返回值被当布尔判断
- [分页组件不认 `current`，必须显式绑 `:model-value`](doc/pagination-model-value.md) —— `<BkPagination>` /
  `<DbPagination>` 只写了 `v-bind="pagination"`
- [筛选值全链路只能是逗号分隔字符串](doc/filter-value-encoding.md) —— 搜索栏与表格列筛选之间传值，或给 `MultipleSelect`
  传 `value` / 写选项 `value`
- [快捷搜索输入校验统一使用搜索项的 validator，并保留原有错误文案](doc/quick-search-validator.md) —— 新增或修改
  `DbQuickSearch` 搜索项输入校验，或准备给搜索项增加 `valueType` / 字段类型映射等隐式校验配置
- [语言包值里的字面花括号必须用 {'@'} 式转义](doc/locale-literal-brace.md) —— 往 `src/locales/*.json` 的值写 `{`
  字面量，或页面报 `Invalid token in placeholder`
- [K8s source 的 retrieve / topo / log / spec / toolbox 请求参数保持 camelCase](doc/k8s-source-camelcase-params.md)
  —— 改 `src/services/source/qdrantHa.ts`、`surrealdbHa.ts`、`surrealdbSingle.ts`、`kubernetesToolbox.ts` 的请求参数名
- [没有兄弟目录时 common/ 这层不该留](doc/redundant-common-dir.md)
  —— 本次改动删掉或合并了某目录下的兄弟目录，使得父目录下只剩一个 `common/`
- [选择器弹窗骨架已按 host-selector 对齐，别再发明第三套](doc/selector-dialog-skeleton.md) ——改
  `components/{cluster-selector,host-selector,instance-selector-new,cluster-resource-selector,machine-resource-selector}/**`
  的弹窗外壳 / PanelTab / 表格容器 / 取值语义，或新写「左表格 + 右结果预览」选择器
- [组件目录必须 kebab-case](doc/component-dir-kebab-case.md) —— 本次新建或重命名带 `Index.vue` 的组件目录
- [批量设置气泡在粘贴时立刻消失](doc/batch-edit-column-paste-dismiss.md) —— 修改
  `views/db-manage/common/batch-edit-column-new/**`，或在 `BatchEditColumn` 默认插槽放标签 / 文本域输入控件
- [DbDialog 默认确定按钮找不到弹窗内容的 submit](doc/db-dialog-submit-provider.md) —— 新增或修改 `DbDialog` 弹窗，使用
  `show-footer` 默认确定且把 `defineExpose({ submit })` 写在与 `DbDialog` 同一组件里
- [WebConsole 连接方式不要复用 RoleSelect](doc/webconsole-select-semantics.md) —— `views/db-manage/common/webconsole/**`
  中 `<RoleSelect>` 的 `v-model` 绑定连接方式而非数据库角色
- [表格列宽优先 min-width，取值落在约定档位](doc/table-column-width.md) —— 本次新增或改了 `TableColumn` 的 `width` /
  `min-width`（不含 `EditableColumn`）
- [有样式的容器不能由 `$slots.x` 决定渲染](doc/slot-wrapper-container.md) —— 改 `components/bkui-vue/**` 里带 class 的
  `v-if="$slots.xxx"` 容器，或给自研基础组件新增插槽出口
- [BkComposeFormItem 里放本地 Db* 组件，第二个控件会掉到下一行](doc/compose-form-item-db-component.md) —— 往
  `<BkComposeFormItem>` 里放 `DbSelect` / `DbInput` / `DbTagInput`，或用它做「输入 + 单位」这类并排布局
- [表单项用 DbFormItem、输入框用 DbInput](doc/db-form-item-db-input.md) —— 本次新增或改到的模板里有 `BkFormItem` /
  `bk-form-item` / `BkInput` / `bk-input`（ESLint 只报 warn，不拦提交）
- [单据详情里的改单数据（内容版本、改单记录）走 props，不用 provide / inject](doc/ticket-modify-data-props.md) —— 改
  `views/ticket-center/common/action-confirm/**` 或 `views/ticket-center/common/ticket-detail/**` 里提交
  `version`、使用改单记录的代码，或新增流程类型入口 / 流程状态组件 / 待办类型
- [不存在的 `Db*` 组件会被当成原生元素静默失效](doc/nonexistent-db-component.md) —— 写 `DbRadio` / `DbRadioGroup` /
  `DbCheckbox` / `DbSwitch` 这类 bkui 组件族里没有 `Db*` 包装的标签；或写 `<BkXxx>` 但 `bkui-vue`
  的 barrel 里没导出该组件（如 `BkSearchSelect`，需显式 `import ... from 'bkui-vue/lib/search-select'`）
- [给 DbTable 传非数值 max-height 会触发 tdesign 固定表头模式，表头飘在表体中间](doc/table-max-height-value.md) —— 给
  `DbTable` / `PrimaryTable` 传 `max-height` / `:max-height`，且取值是 `'auto'` 这类非数字
- [内容区里的 sticky 元素要抵消 `.db-navigation-content-wrapper` 的上内边距](doc/sticky-offset-content-padding.md)
  —— 在页面 / 组件里写 `position: sticky; top: 0`，且该元素位于 `.db-navigation-content-wrapper` 内
- [最终 DB（db_list）只取源集群，不能合并目标集群结果](doc/final-db-only-from-source-cluster.md) —— 评估页调用
  `showDatabasesWithPatterns` 时 `infos` 传了目标集群，或把源/目标集群 `databases` 合并成 `db_list`
- [不要插入临时 DOM + 读几何属性来测文本宽度，溢出判断走 Range 矩形](doc/text-measure-without-reflow.md)
  ——在 ResizeObserver / `useResizeObserver` 回调里调用 `getBoundingClientRect()` **且用于测文本尺寸或判断溢出**
  （只读容器自身宽高做布局换算不算命中；逐个量已渲染子元素宽度找截断点的多子项场景见 B 类），或写「`appendChild`
  → 读宽度/高度 → `removeChild`」测文本尺寸，或改到 `src/utils/calcTextWidth.ts` /
  `src/components/text-overflow-layout/Index.vue`
- [BkPopover 的 default 插槽必须有单一根容器节点](doc/popover-default-slot-single-root.md) —— 写 `<BkPopover>` /
  `<bk-popover>` 的 default 插槽含多个顶层元素 / 顶层裸文本 / 裸 `<slot />` 透传，或 JSX `default: () =>` 返回多根节点

## B 类：只报告，改法未定

- 任何写 `shortcuts: [` 的地方—— [时间范围快捷选项同目录共用一份常量](doc/datetime-range-shortcuts.md)
- 做拖拽改宽度的面板、侧栏、弹窗——
  [可拖拽改宽度不要用 `table-detail-dialog/hooks/use-resize.ts`](doc/resize-panel-width.md)
- `components/db-quick-search/**/value-menu/**`、`components/db-table/components/**` ——
  [筛选下拉面板有两套同源拷贝](doc/filter-panel-fork.md)
- `components/ip-selector/components/CollapseTable.vue`、`db-manage/common/big-data-host-table/**`、
  `db-manage/common/cluster-authorize/components/TargetInstances.vue`，或新写「折叠头部 + 本地分页表」——
  [折叠预览表有 5 份独立实现](doc/collapse-preview-table-fork.md)
- `views/task-history/detail/**` 的重试 / 跳过 / 强制失败 / 确认继续——
  [任务流节点操作有四个独立入口](doc/node-operation-fork.md)
- 改集群搜索条件列表，或改标签筛选选项的编码（`rg -ln "tag_keys#" src`）——
  [集群搜索条件列表有两套 hook，标签选项转换有三份](doc/cluster-search-condition-fork.md)
- `components/{cluster,host,instance}-selector*`、`components/{cluster,machine}-resource-selector/**`
  的预览侧栏，或同形的 `shard-selector` / mongo-host-selector / REDIS_CLUSTER_CUTOFF resource-selector——
  [选择器右侧结果预览视觉是一套](doc/selector-preview-style.md)
- `components/render-row/**`、`components/tag-block/**`、`components/db-quick-search/**/CalcRenderNum.vue`、
  `views/monitor-alarm/**/RenderRow.vue`、`views/monitor-alarm/**/RenderNotifyGroup.vue`、
  `views/staff-manage/global-staff-manage/**/TagList.vue`——在 ResizeObserver 回调里逐个量已渲染子元素宽度，找第一个溢出的 / 能放几个——
  [多子项找截断点的溢出计算改法未定](doc/text-measure-without-reflow.md)

## 已下沉到工具，不用再扫

- 函数参数对象直接属性赋值 → `eslint.config.mjs` 已有 `no-param-reassign`（`props: true`），原地更新用
  `Object.assign`，见 [doc/no-param-reassign.md](doc/no-param-reassign.md)
- `setTimeout(..., 210)` 等标签输入失焦 → `eslint.config.mjs` 的 `no-restricted-syntax`，报错信息指向

  [doc/tag-input-blur-delay.md](doc/tag-input-blur-delay.md)

- `<DbQuickSearch>` 传 `placeholder` → `eslint.config.mjs` 的 `vue/no-restricted-v-bind` /
  `vue/no-restricted-static-attribute`，报错信息指向
  [doc/db-quick-search-placeholder.md](doc/db-quick-search-placeholder.md)
- import 路径含 `/PascalCase/` 目录段 → `eslint.config.mjs` 的 `no-restricted-imports`，报错信息指向
  [doc/component-dir-kebab-case.md](doc/component-dir-kebab-case.md)
