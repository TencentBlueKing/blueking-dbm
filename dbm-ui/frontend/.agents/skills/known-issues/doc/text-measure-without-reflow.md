# 不要插入临时 DOM + 读几何属性来测文本宽度，溢出判断走 Range 矩形

- **命中**：在 ResizeObserver / `useResizeObserver` 回调里调用 `getBoundingClientRect()`，**且用途是测量文本尺寸或判断
  文本溢出**；或写「创建元素 `appendChild` → 读宽度/高度 → `removeChild`」来测文本尺寸；或本次改到了
  `src/utils/calcTextWidth.ts`、`src/components/text-overflow-layout/Index.vue`。
  回调里读容器自身宽高做布局换算、不涉及文本尺寸的**不算命中**（如同步触发元素宽度、算表格高度差）
- **为什么**：`appendChild` → 读几何属性 → `removeChild` 每轮都会强制浏览器同步重算布局。
  这类代码一旦挂在 ResizeObserver 回调里，列表渲染时按「行 × 列」实例数放大成数千次强制回流，主线程长时间无响应
  （性能追踪里 TextOverflowLayout 的 `calcTextWidth` 累计 29.7s、整个 Reflow 53s）
- **改成**：判断文本是否溢出容器，直接量已渲染文本的矩形：对内容里的文本节点 `range.selectNodeContents(node)` →
  `range.getClientRects()`，取各文本节点左右边界的并集跨度对比容器宽度（实现见
  `src/components/text-overflow-layout/Index.vue` 的 `checkContentOverflow`）。容器宽度用
  `ResizeObserverEntry.borderBoxSize[0].inlineSize`，取不到时兜底同一个 entry 的 `contentRect.width`，
  不要在回调里再读 `getBoundingClientRect()`。`contentRect` 是 content-box、`borderBoxSize` 是 border-box，
  容器有 padding / border 时两者不等，需要按 `box-sizing` 归一
- **不要**用 `contentEl.scrollWidth > contentEl.clientWidth` 代替：`.layout-content` 的 `overflow: hidden` 配上
  子元素 `width: 100%` 时，子元素把 `scrollWidth` 撑到等于自身宽度，检测不到溢出；`scrollWidth` 也会被带右侧
  margin/padding 的按钮、span 撑大产生误报
- **存量**：`src/components/text-overflow-layout/Index.vue` 已改为 Range 方案。仍用临时 DOM 测量文本的有 6 个文件：
  - `src/utils/calcTextWidth.ts`（`calcTextWidth` / `calcTextHeight`，临时 div + `getBoundingClientRect`，下列三处经它调用）
  - `src/views/inspection-manage/components/render-dynamic-table/Index.vue`（列宽，请求 `onSuccess` 跑一次）
  - `src/views/exercise-report/components/render-dynamic-table/hooks/useTableData.ts`（列宽，请求 `onSuccess` 跑一次）
  - `src/views/inspection-manage/components/render-dynamic-table/components/FailSlaveInstance.vue`（行高，`calcTextHeight`；
    `checkOverflow` 除 `onSuccess` 外还挂在实例项 `@click` 上，每点一次都跑，不是「每次请求一次」）
  - `src/directives/overflowTips.ts`（`checkOverflow` 建临时 div 读 `getComputedStyle(dom).height` 判断行高，
    由 `beforeShow` 在每次 tooltip 显示前调用，频率最高）
  - `src/components/db-form/index.vue`（`calcLableWidth` 把临时 div 放 `document.body`，循环里逐个 label 改
    `textContent` 再读宽度，由 `MutationObserver(debounce(calcLableWidth, 40))` 触发）

  另有多子项找截断点的一类命中（ResizeObserver 回调里逐个 `getBoundingClientRect()` 量已渲染子项宽度，决定显示哪几项 /
  能放几个）。**改法未定，命中只报告**，不要照抄上面的 Range 方案——它量的是多个子项各自的宽度，不是单块内容的文本溢出：
  - `src/components/render-row/index.vue`（`useResizeObserver(rowRef, debounce(findOverflowIndex, 300))`，量 `textRef`
    和每个 span 找第一个溢出项；`watch(() => props.data)` 也会触发 `findOverflowIndex`）
  - `src/views/monitor-alarm/alarm-group/components/RenderRow.vue`（同构，量 `.render-row-item` 和 `.overflow-collapse-tag`）
  - `src/views/monitor-alarm/monitor-strategy/components/content/components/RenderNotifyGroup.vue`（同构）
  - `src/components/tag-block/Index.vue`（RO 回调 `throttle(calcRenderTagNum)`，量 `rootRef` / `tagListRef` / 每个 `.dbm-tag`
    宽度决定 `renderTagNum`；`watch(() => props.data)` 也会触发）
  - `src/views/staff-manage/global-staff-manage/components/dba-manage/components/db-type/components/TagList.vue`
    （同构，量 `.dbm-tag` 宽度决定 `renderTagNum`）
  - `src/components/db-quick-search/bk-quick-search/components/CalcRenderNum.vue`（RO 回调 `throttle(..., 100)` →
    `calcRenderTagCount`，`nextTick` + `setTimeout` 后量每个 tag 和 `.bk-quick-search-value-tag-label` 宽度决定渲染几个、截断多少）

  取当前列表（三条命令合计覆盖上述两类，第三条多出 5 个只做布局换算的文件，需要排除）：

  ```bash
  cd dbm-ui/frontend
  grep -rnE 'calcTextWidth\(|calcTextHeight\(' src --include='*.ts' --include='*.vue' | grep -v 'src/utils/calcTextWidth.ts'
  grep -rlE 'appendChild' src --include='*.ts' --include='*.vue' | xargs grep -lE 'getComputedStyle|getBoundingClientRect'
  grep -rlE 'ResizeObserver|useResizeObserver' src --include='*.ts' --include='*.vue' | xargs grep -lE 'getBoundingClientRect'
  ```

  第三条当前输出 11 个文件：上面 6 个多子项文件，另 5 个只读容器自身尺寸做布局换算、不算命中：
  `src/components/bkui-vue/dropdown/Index.vue`（触发元素宽度写 CSS 变量）、`src/components/editable-table/hooks/use-resize.ts`
  （容器宽度同步）、`src/components/tdesign-ui/table/components/custom-scroll.vue`（滚动条状态）、
  `src/views/ai-chat/share/components/IframeRender.vue`（iframe 锚点定位）、
  `src/views/resource-manage/pool/components/host-list/Index.vue`（表格高度差）

- **核实**：2026-12-15

## 补充

生命周期钩子的注册时机不在本篇范围内，顺带记一句防止再写反：在 `onMounted` 回调里注册 `onBeforeUnmount` 是**有效**的——
Vue 的 `injectHook` 在执行 hook 前会 `setCurrentInstance(target)`，卸载时会正常触发，也不会告警。真正注册不上的是
在 `await` 之后、或在组件上下文之外注册的钩子。
