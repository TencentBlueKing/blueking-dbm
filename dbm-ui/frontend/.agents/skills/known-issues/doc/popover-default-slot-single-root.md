# BkPopover 的 default 插槽必须有单一根容器节点

- **命中**：写 `<BkPopover>` / `<bk-popover>` 时，default 插槽（剔除 `#content` 等具名插槽后）不是单一根元素——含多个顶层元素、顶层裸文本（如 `(` / `/` 与 `<span>` 混排），或封装组件里直接 `<slot />` 透传而不包容器；`<script setup lang="tsx">` 里 `default: () => ...` 返回多个根节点同理
- **为什么**：bkui-vue Popover 取默认插槽首个根 DOM 节点作为触发锚点，多个顶层节点 / 顶层文本会形成 fragment，导致触发器绑定错位、浮层不显示或定位异常
- **改成**：用一个容器元素把 default 插槽内容整体包住，例如 `<span> ... </span>`；封装透传时写 `<span><slot /></span>`（同 `src/components/disk-pop-info/DiskPopInfo.vue`、`src/components/spec-detail-popover/Index.vue`）
- **不要**：不要把多个顶层节点、裸文本或裸 `<slot />` 直接放进 `<BkPopover>`，再指望调用方保证单根
- **存量**：0 条。裸 `<slot />` 透传可直接搜：`rg -n -U '<(BkPopover|bk-popover)\b[^>]*>\s*<slot\s*/>' src --glob '*.vue'`；逐处核对 default 插槽是否单根用 `rg -n '<(BkPopover|bk-popover)' src --glob '*.vue'` 列出全部位置再看，当前 79 处均为单一根元素（JSX 处看 `default: () =>` 返回值）
- **核实**：2026-12-28
