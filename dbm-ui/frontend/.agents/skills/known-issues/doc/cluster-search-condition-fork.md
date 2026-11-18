# 集群搜索条件列表有两套 hook，标签选项转换有三份

- **命中**：改集群搜索条件列表，或改标签筛选选项的编码格式。定位：`rg -ln "tag_keys#" src`

- **为什么**：集群搜索条件有两套独立实现——列表页走 `src/hooks/useClusterQuickSearch.ts`（声明 16 个条件，按集群类型取舍），集群选择器走 `src/components/cluster-selector/components/useSelectorSearch.ts`（8 个基础条件 + 标签），各自维护、已经漂移（同一个「集群名称」条件，列表页叫「集群标识（集群名称 / 别名）」）。

  更硬的问题是把 `listTag` 结果转成两级级联选项的那段逻辑（父节点 `tag_keys#<key>`、子节点 `tag_ids#<id>`）在 **3 个文件**里重复。tag 的编码前缀是和后端约定的，改一次要同时改 3 处，漏一处就是那个入口的标签筛选静默失效。其中 `src/hooks/useClusterQuickSearch.ts` 那份（`getTagCascaderList`）在转换时还会写 `tagKeyMap`（`tag_ids#<id>`、`tag_keys#<key>` → 标签键），列表页搜索栏按标签键拆分标签（`getValueGroupName`）靠它取分组名。列表页搜索栏的标签面板是自定义的 `ClusterTagPanel`，表头列筛选是同样交互的 `ClusterTag`（`src/components/db-table/components/ClusterTag.vue`，两份是同源拷贝，改一份要看另一份）：标签键不能直接勾选，用「任意值」代表 `tag_keys#<key>` 且与该键的标签值互斥；只有集群选择器仍是级联多选，可以直接勾标签键。

- **改成**：改 tag 选项转换时，先跑 `rg -ln "tag_keys#" src`：3 个转换文件逐个改到；两个标签面板（`ClusterTagPanel.vue`、`ClusterTag.vue`）不做转换，只在注释里写了编码，确认父级仍代表「任意值」即可。改搜索条件时，在另一个 hook 里查一下同名条件（同 `id`）是否也该跟着改，有就报告。

  `listTag` → 级联选项 那段抽成公用函数是安全的（3 份输入输出一致），抽的时候要给 `useClusterQuickSearch.ts` 留出写 `tagKeyMap` 的出口，否则列表页的标签会全部退回不拆分的「标签」；那是独立改动，不要夹在别的需求里做。

- **不要**：把两个 hook 合并。条件集和文案都不同（选择器 8 个基础条件 + 标签 vs 列表页 16 个），合并会改掉选择器弹窗的搜索交互；而且选择器的 `queryBizClusterAttrs` 结果还要经 `columnAttrs` 供表格列筛选用，列表页那边走的是独立的 `useClusterColumnFilter`，两者的数据出口也不一样。

- **存量**：`rg -ln "tag_keys#" src`，2026-12-01 跑出 5 处，3 处是转换、2 处是标签面板：
  - `src/hooks/useClusterQuickSearch.ts`
  - `src/hooks/useClusterColumnFilter.ts`
  - `src/components/cluster-selector/components/useSelectorSearch.ts`
  - `src/components/db-quick-search/bk-quick-search/components/create-area/components/value-menu/components/ClusterTagPanel.vue`（面板）
  - `src/components/db-table/components/ClusterTag.vue`（面板）

- **核实**：2026-12-01
