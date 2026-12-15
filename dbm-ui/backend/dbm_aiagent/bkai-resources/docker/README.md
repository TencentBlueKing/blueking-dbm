# DBM AIDEV 初始化镜像

默认基于 `bk-aidev-init:0.1.7`，可通过构建参数 `BKAI_INIT_IMAGE` 覆盖。

Skill Dockerfile 统一写成：

```dockerfile
FROM {{ BKAI_AGENT_IMAGE_REPO | required }}/bkdbm-aidev-skills-env:0.0.1-alpha.17
```

- `BKAI_AGENT_IMAGE_REPO`（不带末尾 `/`）由部署侧通过环境变量传入，入口脚本在 `validate` 和 `sync` 阶段统一以 `--var BKAI_AGENT_IMAGE_REPO=...` 注入渲染。
- 多租户模式下需设置 `BKPAAS_MULTI_TENANT_MODE=true`，显式传入应用实际归属租户 `BKAI_TENANT_ID`（不默认 `system`），且 `BKAI_SPACE` 传完整空间 ID（如 `system-bkaidev`）。
- 生产部署应留空 `BKAI_USERNAME`，由 Helm 注入 `BKPAAS_ADMIN_USERNAME`，交由 `bkai-init` 向 BK User 解析真实 `bk_username`。
- 平台级应用资源统一声明 `generate_type: global`（单租户下由 AIDEV 自动转为 `public`）。
