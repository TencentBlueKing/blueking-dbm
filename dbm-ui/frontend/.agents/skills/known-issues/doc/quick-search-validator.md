# 快捷搜索输入校验统一使用搜索项的 validator

- **命中**：新增或修改 `DbQuickSearch` 搜索项输入校验，或准备给搜索项增加 `valueType` / 字段类型映射等隐式校验配置
- **为什么**：搜索项已有 `validator?: (value: string) => boolean | string`，`create-area` / `TagEdit` / `SuggestMenu` 三处已统一调用；再引入 `valueType` 字段类型映射会形成第二套校验入口，导致配置分散且容易绕过显式校验
- **改成**：搜索项直接配置 `validator`；可复用的格式校验统一放 `src/common/regex.ts`（如 `isValidDomainSearchValue`、`isValidIntegerSearchValue`、`isValidIpOrIpPortSearchValue`、`isValidPortSearchValue`），例如：
  ```ts
  {
    id: 'cluster_ids',
    name: 'ID',
    type: 'multiple-input',
    validator: isValidIntegerSearchValue,
  }
  ```
  **替换原有带错误文案的 validator 时必须保留错误信息**：原有逻辑失败会返回 `t('ID 只支持数字')` / `t('单号只支持数字')` / `t('格式错误')` 等文案，不能直接换成只返回 boolean 的公共函数（会退化成通用「格式不正确」），应写：
  ```ts
  validator: (value: string) => (isValidIntegerSearchValue(value) ? true : t('ID 只支持数字')),
  ```
  特殊逻辑（排除 IP/域名、按业务规则排除等）写内联 `validator`，参数显式标注 `value: string`。`validator` 仅在字段 `type` 为 `input` / `multiple-input` 时生效，文本输入项要显式声明 `type`
- **不要**：不要新增 `valueType` / `FieldValueType` 或在组件内按字段类型自动套校验；不要只在搜索项写 `validator` 却省略 `type: 'input' | 'multiple-input'`；不要用返回 boolean 的公共校验函数直接替换原有带错误文案的 validator
- **存量**：运行 `grep -rnE "valueType: *'" src/components/db-quick-search src/hooks src/views src/components` 无输出（`db-configure` 里的 `valueTypeFilter` / `valueTypeOptions` 是同名业务变量，不属于搜索项配置）
- **核实**：2026-12-23
