# Redis 集群负载判定与状态标签接入说明

本文档介绍：

1. 如何通过集群优先级标签配置负载判定阈值；
2. 负载结果如何计算并写入集群状态（`load_status`）；
3. 其他 DB 组件 / 同学如何接入这套机制。

---

## 1. 整体流程

```text
集群打优先级标签（db_meta_tag：优先级=P0/P1/P2/P3）
        ↓
负载计算时动态读取 ClusterLoadRule 表阈值
        ↓
查询蓝鲸监控指标（cpu / mem / connections / disk / io）
        ↓
指标值与阈值比较：> max 为 high，< min 为 low
        ↓
集群汇总：任意组件 high 则 high，全部 low 才 low
        ↓
负载状态写入 ClusterState 表（state_key = load_status）
        ↓
集群列表、状态接口、快捷搜索读取 states / 按 load_status 过滤
```

无优先级标签的集群，默认按 **P2** 规则处理。

---

## 2. 配置接入（DBA / 使用方）

### 2.1 给集群打优先级标签

复用现有集群标签体系：

- 标签表：`db_meta_tag`
- 标签键：`优先级`
- 标签值：`P0` / `P1` / `P2` / `P3`
- 标签类型：集群标签 `TagType.CLUSTER`

DBA 可通过现有集群打标功能维护，例如：

| 标签键 | 标签值 |
| --- | --- |
| 优先级 | P0 |
| 优先级 | P1 |
| 优先级 | P2 |

匹配规则：

| 集群优先级标签 | 使用的规则 |
| --- | --- |
| 打了 `优先级=P0`，且配置了 P0 规则 | P0 规则 |
| 打了 `优先级=P0`，但没配置 P0 规则 | 回退 P2 规则 |
| 没打 `优先级` 标签 | 按 P2 规则处理 |
| 指定规则均未命中 | 回退 `tag_value=""` 的默认规则，再回退代码默认阈值 |

### 2.2 配置负载判定阈值

#### 方式一：REST API

接口路径：`/apis/monitor/cluster_load_rule/`

支持标准 CRUD：GET 列表、POST 创建、PUT/PATCH 更新、DELETE 删除，需要 `GLOBAL_MANAGE` 权限。

创建 P0 `cpu` 规则示例：

```json
{
  "bk_biz_id": 0,
  "db_type": "redis",
  "cluster_type": "",
  "tag_key": "优先级",
  "tag_value": "P0",
  "machine_type": "redis",
  "metric": "cpu",
  "max_value": 50,
  "min_value": 20,
  "priority": 10,
  "is_enabled": true
}
```

字段说明：

| 字段 | 说明 |
| --- | --- |
| `bk_biz_id` | 业务 ID，`0` 表示平台默认规则；业务级规则优先于平台级 |
| `db_type` | DB 组件类型，例如 `redis` |
| `cluster_type` | 集群类型；为空表示该 DB 组件下所有集群类型 |
| `tag_key` | 匹配的集群标签键，默认 `优先级` |
| `tag_value` | 标签值，例如 `P0`；为空表示未命中标签时的默认规则 |
| `machine_type` | 机器类型，例如 `redis` / `twemproxy` / `predixy` / `tendisssd` / `tendisplus` |
| `metric` | 指标名，例如 `cpu` / `mem` / `connections` / `disk` / `io` |
| `max_value` | 高负载阈值，指标值 `> max_value` 判定为 `high` |
| `min_value` | 低负载阈值，指标值 `< min_value` 判定为 `low`；为空时回退默认低阈值 |
| `priority` | 规则优先级，越大越优先 |
| `is_enabled` | 是否启用 |

接口列表支持按 `bk_biz_id`、`db_type`、`cluster_type`、`tag_key`、`tag_value`、`machine_type`、`metric`、`is_enabled` 过滤。

#### 方式二：Django Admin

进入 Django Admin 的 `ClusterLoadRule` 管理页面，可直接新增、编辑、启停规则。

### 2.3 默认 P2 规则初始化

初始化数据来自 `DEFAULT_CLUSTER_LOAD_RULES`，由以下机制写入数据库：

- 数据迁移：`0044_seed_default_p2_cluster_load_rules.py`
- 迁移后兜底：`db_monitor/apps.py` 的 `post_migrate` 钩子调用 `ClusterLoadRule.init_default_rules()`，幂等补种缺失规则
- 已有规则不会被覆盖，禁用的规则不会被重新启用；若记录被删除，下次执行迁移会重新创建
- 初始化默认规则时，若存量 `SystemSettings(CLUSTER_LOAD_RULE)` 已配置对应 `(machine_type, metric)` 的自定义阈值，会优先继承该阈值落库，避免覆盖线上存量配置

默认 P2 阈值（与旧代码默认值一致）：

| 机器类型 | 指标 | max | min |
| --- | --- | --- | --- |
| redis | cpu | 60 | 20 |
| redis | mem | 70 | 20 |
| redis | connections | 20000 | 2000 |
| twemproxy | cpu | 60 | 20 |
| twemproxy | mem | 70 | 20 |
| twemproxy | connections | 20000 | 2000 |
| predixy | cpu | 60 | 20 |
| predixy | mem | 70 | 20 |
| predixy | connections | 20000 | 2000 |
| tendisssd | cpu | 60 | 20 |
| tendisssd | mem | 70 | 20 |
| tendisssd | disk | 20000 | 2000 |
| tendisssd | io | 20000 | 2000 |
| tendisplus | cpu | 60 | 20 |
| tendisplus | mem | 85 | 20 |
| tendisplus | disk | 20000 | 2000 |
| tendisplus | io | 20000 | 2000 |
| tendisplus | connections | 20000 | 2000 |

> 部署时需要执行 `python manage.py migrate db_monitor` 落库；如果本地之前执行过旧的 P3 默认迁移，需清理历史 P3 默认记录。

---

## 3. 负载状态存储与查询

### 3.1 写入到哪里

负载计算结果写入集群状态表 `ClusterState`（模型 `db_meta.models.ClusterState`），字段为：

- `state_key = "load_status"`
- 取值：`high`（高负载）、`low`（低负载）
- 展示文案：`高负载` / `低负载`
- 支持列表过滤：`state__load_status=high`

写入逻辑位于 `db_monitor/tasks.py` 的 `sync_cluster_load_state`，由后台周期任务 `sync_cluster_load_from_monitor`（固定 24h 标准时间窗口）调用 `sync_cluster_load_by_cluster_type(..., update_state=True)` 刷新：

- 计算结果为 `high` / `low`：批量 `bulk_mark` 写入；
- 计算结果为空、集群不再处于高/低负载：`bulk_unmark` 清除旧状态，避免展示过期状态；
- 监控无数据导致 `load_status_map` 为空时跳过同步，避免误清全业务状态；
- 状态写入异常只记录日志，不影响负载查询接口返回。

> 负载查询接口 GET `/apis/dbbase/query_cluster_load/` 仅返回查询结果，不会更新 `ClusterState`；传入自定义 `time_range` 也不会污染全局状态。

### 3.2 状态框架 Schema

Redis 系列集群已注册 `RedisClusterStateSchema`：

- 文件：`dbm-ui/backend/db_meta/api/cluster_state/schemas/redis.py`
- 公共字段：`phase` / `status` / `running_ticket`
- Redis 负载字段：`load_status = ClusterLoadField()`
- 覆盖 `ClusterType.redis_cluster_types()` 中的所有 Redis 集群类型

默认展示字段已配置在 `DEFAULT_CLUSTER_STATE_DISPLAY_FIELDS`：

```text
status, phase, load_status
```

### 3.3 查询示例

查询字段定义：

```http
GET /apis/cluster_state/bizs/{bk_biz_id}/schema/?cluster_type=RedisInstance
```

集群列表接口在返回的每行数据中挂载 `states`，结构类似：

```json
{
  "states": {
    "phase": { "value": "online", "display": "已启用" },
    "status": { "value": "normal", "display": "正常" },
    "load_status": { "value": "high", "display": "高负载" }
  }
}
```

列表过滤负载状态：

```text
state__load_status=high
```

按状态过滤集群：

```python
from backend.db_meta.api.cluster_state import ClusterStateService

# 读取负载状态
states = ClusterStateService.batch_get(cluster_ids, keys=["load_status"])
# states[cluster_id]["load_status"].value == "high" / "low"

# 按负载状态过滤
cluster_ids = ClusterStateService.filter_cluster_ids(cluster_queryset, load_status="high")
```

---

## 4. 开发接入：新 DB 组件 / 新状态字段

### 4.1 新增一个 DB 组件的负载判定

1. **补充机器类型映射和指标 PromQL**：在 `dbm-ui/backend/db_monitor/constants.py`
   - `CLUSTER_TYPE_LOAD_RULES` 增加集群类型与机器类型映射；
   - `CLUSTER_MACHINE_LOAD_QUERY_TEMPLATE` 增加机器类型的指标和默认阈值；
   - 如有新的监控查询模板，增加对应的 PromQL 模板；
   - `ClusterLoadRule.db_type` / `machine_type` 使用已有 `DBType` / `MachineType` 枚举，必要时补充枚举值。

2. **补充默认规则**：将新组件默认阈值加入 `DEFAULT_CLUSTER_LOAD_RULES`，并新增数据迁移或调用 `ClusterLoadRule.init_default_rules()` 初始化；`ClusterLoadRule` 已包含 `db_type`、`cluster_type`，可直接复用。

3. **注册集群状态 Schema**：在 `dbm-ui/backend/db_meta/api/cluster_state/schemas/` 下新增组件文件，例如 `mysql.py` 同级的 `mongo.py`：

   ```python
   from backend.db_meta.api.cluster_state.fields.common import ClusterLoadField
   from backend.db_meta.api.cluster_state.registry import register_state_schema
   from backend.db_meta.api.cluster_state.schemas.common import CommonClusterStateSchema
   from backend.db_meta.enums import ClusterType

   CLUSTER_TYPES = [cluster_type.value for cluster_type in ClusterType.redis_cluster_types()]

   @register_state_schema(cluster_types=CLUSTER_TYPES)
   class MongoClusterStateSchema(CommonClusterStateSchema):
       load_status = ClusterLoadField()
   ```

   - 属性名必须与字段的 `key` 一致（当前 `load_status`）；
   - 继承 `CommonClusterStateSchema` 自动拥有 `phase`、`status`、`running_ticket`；
   - 新 Schema 会被 `registry.autodiscover()` 自动导入，无需修改 `schemas/__init__.py`。

4. **配置默认展示字段**：在 `configuration/constants.py` 的 `DEFAULT_CLUSTER_STATE_DISPLAY_FIELDS` 中增加新集群类型，决定前端默认展示哪些状态字段；线上也可以在 `SystemSettings.CLUSTER_STATE_DISPLAY_FIELDS` 中覆盖。

5. **补充前端支持（如果需要页面展示）**：
   - `dbm-ui/frontend/src/hooks/useClusterStateSchema.ts` 的 `clusterStateSupportedTypes` 加入对应集群类型；
   - 集群列表接入 `ClusterStateColumn`，集群详情接入 `ClusterStateInfo`；
   - 目前 Redis 列表仍使用原有 `ClusterLoad` 组件，后端 `load_status` 状态已存储但前端列表尚未切换到「运行概况」列。

6. **验证**：
   - `python manage.py check` 会执行 `cluster_state.E001/E002` 校验 Schema/字段声明；
   - 执行相关单测：
     - `backend/tests/db_monitor/models/test_cluster_load_rule.py`
     - `backend/tests/db_meta/api/cluster_state/test_redis_fields.py`
     - `backend/tests/db_services/cluster_state/test_views.py`

### 4.2 新增状态字段的规范

遵循 `dbm-ui/backend/db_meta/api/cluster_state` 现有约定：

- 数据已有专表（如 `Cluster.phase`）→ 继承 `NativeStateField`；
- 数据没有现成实体、需要写入状态表 → 继承 `StoredStateField`，按需声明 `choices`、`filterable`、`writable`、`extra_class`；
- 字段 `key` 必须匹配 `^[a-z][a-z0-9_]{0,63}$`，不能与 `clusters / keys / strict / cluster_types` 重名；
- 同一集群类型只能注册一个 Schema；
- 业务读写统一走 `ClusterStateService.batch_get / bulk_mark / bulk_unmark`，不要绕开 Service 直接操作字段或 `ClusterState` 表。

---

## 5. 关键文件清单

| 文件 | 作用 |
| --- | --- |
| `dbm-ui/backend/db_monitor/models/cluster_load.py` | `ClusterLoadRule` 模型与默认规则初始化 |
| `dbm-ui/backend/db_monitor/migrations/0043_clusterloadrule.py` | 创建规则表 |
| `dbm-ui/backend/db_monitor/migrations/0044_seed_default_p2_cluster_load_rules.py` | 初始化 P2 默认规则 |
| `dbm-ui/backend/db_monitor/constants.py` | 默认阈值、指标 PromQL、优先级标签常量 |
| `dbm-ui/backend/db_monitor/tasks.py` | 负载查询、阈值匹配、状态写入 |
| `dbm-ui/backend/db_monitor/admin.py` | Django Admin 配置入口 |
| `dbm-ui/backend/db_monitor/views/cluster_load_rule.py` | 规则 CRUD API |
| `dbm-ui/backend/db_meta/api/cluster_state/fields/common/cluster_load.py` | `load_status` 状态字段定义 |
| `dbm-ui/backend/db_meta/api/cluster_state/schemas/redis.py` | Redis 集群状态 Schema 注册 |
| `dbm-ui/backend/configuration/constants.py` | 默认状态展示字段配置 |
