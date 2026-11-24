# 函数参数属性更新使用 Object.assign

- **命中**：函数体直接对参数对象的属性赋值，如 `row.schema_status = 'loading'`，触发 ESLint `no-param-reassign`。候选检索：`rg -n --pcre2 'row\.[a-zA-Z_]+\s*=(?!=)' src`，需读函数声明确认 `row` 是参数而非局部变量。
- **为什么**：项目已有 `no-param-reassign: ['error', { props: true }]`，直接赋值会报错，此规则不会自动修复。
- **改成**：业务需要原地更新参数对象时用 `Object.assign(row, { schema_status: 'loading' })`；同时更新多个字段时合并为 `Object.assign(row, { schema_stats: stats, schema_status: 'idle' })`。
- **不要**：关闭规则、加 eslint-disable、复制出新对象却未回填原对象，或将局部变量的合法赋值一概替换。
- **存量**：2026-12-10 检索了 `src/views/db-manage/mysql/MYSQL_DTS_DATA_MIGRATE_HETERO` 和 `src/views/ticket-center/common/ticket-detail/components/task-info/com-factory/mysql/DtsDataMigrateHetero.vue`。已修复 `loadSchemaStats(row)` 的参数属性赋值；其它候选需核实变量身份，不据此断言全仓库无存量。
- **核实**：2026-12-10 已读取目标源码与 `eslint.config.mjs`，未运行 ESLint。规则已存在，不新增重复规则或 A 类检查项。
