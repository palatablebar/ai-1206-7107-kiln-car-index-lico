# 接口与数据契约规范 (`SPEC.md`)

## 1. 数据模型契约

### 1.1 窑车增量事件 (`KilnDeltaEvent`)

- `event_id`: 非空字符串，全局唯一事件编号
- `car_alias`: 字符串，窑车原始标识（支持中文编号、厂内简码与条码）
- `canonical_hint`: 可选字符串，提示归属规范车号
- `alias_group`: 字符串列表，声明同车等价别名集合
- `kiln_track`: 字符串，隧道窑线别（如 `TK-A` / `TK-B`）
- `slot_index`: 整数 (`>= 1`)，窑车入窑位序
- `firing_zone`: 字符串，目标烧成带温区（如 `preheat_650`、`oxidize_1050`、`firing_1280`、`soak_1310`、`cool_420`）
- `atmosphere`: 枚举字符串 (`oxidation` / `reduction` / `neutral`)
- `batts_spec`: 字符串，耐火棚板规格（如 `SiC-420x380x18`、`Mullite-450x400x20`）
- `load_weight_kg`: 浮点数 (`> 0`)，装坯总重量
- `ware_density_g_cm3`: 浮点数 (`> 0`)，瓷坯体积密度
- `zone_temps_c`: 浮点数列表，各测温点温度读数
- `logical_seq`: 整数 (`>= 0`)，单调事件序号
- `updated_ts`: 整数时间戳（秒）
- `op`: 操作类型 (`upsert` / `retire`)

### 1.2 耐火板崩裂撤单记录 (`BattsSpallRevoke`)

- `revoke_id`: 字符串，撤单单号
- `car_id`: 字符串，规范化或别名窑车编号
- `reason`: 字符串，崩裂/修窑原因（如 `sic_batts_spall`、`pusher_jam`、`lining_repair`）
- `start_ts`: 整数，禁用起始时间戳（包含）
- `end_ts`: 整数，禁用结束时间戳（不包含，要求 `start_ts < end_ts`）
- `epoch`: 整数，关联世代号
- `severity`: 字符串 (`critical` / `major` / `maintenance`)

### 1.3 检索请求 (`CarSearchQuery`)

- `query_zones`: 字符串列表，期望烧成温区特征
- `atmosphere`: 可选字符串，期望气氛
- `batts_spec`: 可选字符串，耐火棚板规格过滤
- `target_density`: 浮点数 (`> 0`)，目标瓷坯密度
- `max_load_kg`: 可选浮点数，最大承载重量上限
- `query_ts`: 整数，目标入窑调度时间戳
- `top_k`: 整数 (`>= 1`)，返回条数上限

## 2. HTTP JSON API 规范

所有响应均返回 `application/json; charset=utf-8`。参数格式错误、JSON 语法错误、非法区间（如 `start_ts >= end_ts`）或缺失必填字段统一返回 HTTP `400` JSON：

```json
{"error": "BAD_REQUEST", "detail": "..."}
```

| 方法与路径 | 说明 | 请求体关键字段 |
|---|---|---|
| `GET /healthz` | 探针检查 | 无 |
| `GET /routes` | 路由清单 | 无 |
| `POST /api/kiln/ingest` | 解析并归并窑车增量流 | `events`: 事件列表 |
| `POST /api/kiln/publish` | 提交双缓冲新世代索引 | `expected_epoch`, `events`, `operator`, `note` |
| `POST /api/kiln/revoke` | 写入半开崩裂撤单墓碑 | `revoke_id`, `car_id`, `start_ts`, `end_ts`, `reason` |
| `POST /api/kiln/rollback` | 回滚至指定历史世代 | `expected_epoch`, `target_epoch`, `reason` |
| `POST /api/kiln/search` | 两路 RRF 检索与良率排序 | `query_zones`, `target_density`, `query_ts`, `top_k` |
| `GET /api/epoch/state` | 查询当前活跃世代与双缓冲状态 | 无 |
| `POST /api/eval/harness` | 执行离线 Recall/MRR/NDCG 评测 | `cases`: 评测样本列表, `k` |
| `GET /api/audit/chain` | 查询并校验 SHA-256 哈希链审计台账 | 无 |

## 3. CLI 子命令规范

入口：`python3 -m kiln_car_index.cli <subcommand> [options]`

- `demo`：加载种子与样本流执行增量归并、世代发布、崩裂撤单、检索排序、离线评测与哈希链验证。
- `degraded`：验证空集/全负样本评测保护、陈旧世代提交拦截、极端 logits 数值稳定性及回滚缓存失效。
- `publish --events <path> [--expected-epoch N]`：将指定事件文件发布为新世代。
- `rollback --expected-epoch N --target-epoch M [--reason TEXT]`：执行世代回滚。
- `search --zone Z [--atmosphere A] --density D --ts T [--top-k K]`：执行窑车检索与良率排序。
