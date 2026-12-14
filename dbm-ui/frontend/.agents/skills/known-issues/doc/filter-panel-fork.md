# 筛选下拉面板有两套同源拷贝，改一处要看另一处

- **命中**：改 `src/components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/**` 或
  `src/components/db-table/components/**` 下的筛选面板，尤其是两边同名的 `useMenuList` / `renderList` /
  `MultCascader`。定位：`rg -ln 'useMenuList' src`
- **为什么**：两套是同源拷贝（连 `expanedParent` 这个拼写错误都一起复制），此后各自改动已经漂移：远程搜索时是否还叠加本地过滤、特殊选项是否置底、关键字是否支持多值分割，四个下拉给出四种答案。只修被打开的那一份，另一份的同样缺陷会原样留着
- **改成**：改动一并在另一套里检查同样写法，有就报告
- **不要**直接让两边复用同一个面板组件：宿主形态不同（表头 popover 宽度跟随列宽，vs
  搜索框下的 tippy 面板宽度自适应内容），模板与样式几乎没有重合，强行合并会把两个宿主的布局约束缠在一起。也**不要**只做「把
  db-table 那份补齐到和 quick-search 一致」：这次能补齐，下次改动仍然是两处
- **存量**：两份 `useMenuList.ts` 的防抖与请求序号已对齐（db-table 那份的远程关键字仍未走
  `splitSearchKeyword` 多值拆分）；拼错的 `expanedParent` 现在只剩 `src/components/db-table/components/MultCascader.vue`
  一个文件（`rg -n expanedParent src`），quick-search 那份已改名，是漂移的又一个实例
- **核实**：2026-09-23

## 表头新增级联筛选

新增与单据类型同类的表头筛选时，直接复用 `src/components/db-table/components/MultCascader.vue`，页面只负责候选树、`value` 和 `change` 到查询字段的转换，不另写搜索框、左右分栏、复选框与对应样式。此规则不要求将搜索栏和表头两套公共实现强行合并。

在自带 popover 中复用表头面板时，也必须复用宿主样式结构：`t-table__filter-pop` → `t-table__filter-pop-content` → `t-table__filter-pop-content-inner`；底栏使用 `t-table__filter--bottom-buttons`。搜索框底线样式依赖这些父级选择器，仅引入组件而套业务自定义 padding、固定宽度和底栏样式，会导致外观偏离原表头。不新增业务 CSS 来修补公共面板外观。默认样式位于 `src/components/tdesign-ui/table/components/table.less` 和 `src/styles/td-patch.less`。

子项可以按 `字段#值` 编码，回显为逗号分隔字符串，提交前解码到实际查询字段。不要仅因复用了多选面板就擅自将单值接口改成多值：资源归属的 `for_biz` 经 `Number(forBiz)` 转换，仍只接受一个业务 ID；不把整个编码串直接传给接口。

已核对的复用入口：`src/views/resource-manage/pool/components/host-list/components/ResourceOwnerFilter.vue`；筛选接入位置：`src/views/resource-manage/pool/components/host-list/hooks/use-column-filter.ts`；协议位置：`src/views/resource-manage/pool/components/host-list/components/search-box/search.ts`。本次仅核对源码和差异，未进行类型检查、lint 或页面验证。

## 普通列筛选走 TableColumn filter

- **命中**：`rg -n -U '<template #title>\s*<HeaderFilter' src/views/resource-manage/pool/components/host-list`；或新增普通枚举列筛选时，在 `TableColumn` 的 `#title` 中自写筛选弹层和「查询 / 清空 / 取消」底栏。
- **为什么**：项目已有标准多选面板和重置、确认底栏，自定义标题槽会造成外观及交互不一致。
- **改成**：`<TableColumn col-key="bk_cloud_name" :filter="bkCloudFilter" :title="t('管控区域')" :width="100" />`；配置使用 `component: markRaw(MultipleSelect)`、`props: { list }`、`showConfirmAndReset: true`。表格绑定 `:filter-value` 和 `@filter-change`，将展示列 key 映射为后端查询字段，值保持逗号分隔字符串。候选 label 使用 `名称[ID]`，value 为字符串，并按 ID 去重；复用已有全量候选，不从远程分页的当前页取值。
- **不要**：仅将自定义按钮改名，或另写 CSS 模仿公共面板。组合字段和区间输入也优先使用 `TableColumn.filter.component`，不是保留自定义标题槽的理由；先核对协议，再用薄适配保留原语义，不统一强改为枚举多选。
- **存量**：目标页面全部 12 个已有筛选列已接入标准 filter，上述命令无命中。2026-12-17 经用户确认删除无引用的旧 `HeaderFilter.vue`，并清除搜索字段组件仅供旧表头使用的 `onlyField` 分支及样式；后续新增筛选仍按本条检查。
- **核实**：2026-12-17，逐项核对目标页、集群列表的 `CommonColumn.vue`、`useClusterColumnFilter.ts` 及表格封装；仅源码核对，未执行类型检查、lint 或页面验证。

IP 使用 `MultipleInput`；枚举按原协议选择 `SingleSelect` 或 `MultipleSelect`；资源归属的适配组件复用 `MultCascader`，业务及 DB 类型单选、标签多选；CPU、内存、磁盘用双端区间适配组件，保留 `下限-上限` 和规格互斥。所有组件均不自写弹层或底栏，统一 `showConfirmAndReset: true`。地域变化清空园区，DB 类型变化清空规格及规格类型；确认、重置仍通过同一查询状态更新搜索面板与表头。

该问题需要区分普通枚举与组合字段的业务意图，不能仅按 `#title` 语法形态全局禁止，因此记录为人工检查项。

## 补充

四份 `renderList` 的差异：

| 文件 | remoteSearch 时跳过本地过滤 | 特殊选项置底 | 关键字匹配 |
| --- | --- | --- | --- |
| quick-search `Select.vue` | 有 | `SpecialOptions.PUBLIC` | `isSearchKeywordMatch`（支持多关键字） |
| quick-search `MultSelect.vue` | 有 | `SpecialOptions.EMPTY` | `isSearchKeywordMatch` |
| db-table `SingleSelect.vue` | 无 | 无 | `label.toLowerCase().includes` |
| db-table `MultipleSelect.vue` | 有 | 无 | `label.toLowerCase().includes` |

`SpecialOptions` / `specialOptionLabelMap`（`src/common/const/specialOptions.ts`）是做对的那一层，两套面板都从这里取「未知」「通用」的值与文案；它只统一了值和文案，没统一「这些特殊值排在哪、什么时候画分隔线」。

要抽的话，边界是「候选列表的排序与过滤」这个纯函数（输入 list、已选值、keyword、remoteSearch、置底值，输出渲染列表），不涉及模板与样式。

`src/views/resource-manage/common/components/ip-search/Index.vue` 是第三处拷贝痕迹（与 `bk-quick-search`
的 create-area 有逐字相同的注释与分隔符解析流程），是否也复制了面板逻辑未确认。
