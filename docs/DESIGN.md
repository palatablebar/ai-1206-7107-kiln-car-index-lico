# 架构设计文档 (`DESIGN.md`)

## 1. 系统定位与总体拓扑

`kiln_car_index` 服务于日用瓷隧道窑生产排产场景，将窑车实时增量状态、烧成曲线温区、耐火棚板规格与检修/崩裂禁用档期统一纳入多世代索引引擎，通过双缓冲世代切换与乐观锁机制保障读视图一致性。

系统采用分层与物理子包隔离的 DAG 架构：

1. **基础契约与采集层**：
   - `kiln_delta_ingestor`：接收异步增量流，规范化车号别名并执行等价类归并，按全序时间戳与事件序号输出顺序无关的窑车快照集合。
   - `batts_spall_revoker`：管理推板/棚板崩裂撤单墓碑与周期修窑禁用窗口，严格遵守半开区间 `[start_ts, end_ts)` 语义。
2. **索引与检索层**：
   - `firing_zone_inv_idx`：围绕烧成带温区段、氧化/还原气氛及棚板规格建立倒排索引段，并以 `config_hash` 区分不同世代视图。
   - `car_slot_retriever`：并发查询温区词项倒排与坯体密度兼容性通道，以 RRF 秩融合规避量纲差异，再按查询时刻过滤半开禁用窗内的窑车。
   - `kiln_yield_ranker`：对检索候选执行数值稳定的良率概率估计与多温区序列批不变归约，输出最终排序分值。
3. **世代控制与审计层**：
   - `kiln_epoch_db` + `car_gen_controller`：通过 SQLite WAL `BEGIN IMMEDIATE` 事务维护单调递进世代号与双缓冲活跃指针（`slot_a` / `slot_b`），完成发布切换或崩裂回滚后广播失效下游缓存。
   - `tunnel_audit_store`：记录每一次发布、撤单、回滚事件至 SHA-256 哈希链，支持 `fsync + os.replace` 原子 JSON 落盘。
   - `kiln_eval_harness`：面向回归基线执行离线召回与排序评测，保护空命中池与全负样本桶场景。
4. **编排与接入层**：
   - `kiln_orchestrator`：协调各子包完成增量构建、发布、撤单、回滚、检索与评测。
   - `cli` / `server`：分别提供命令行运维子命令与标准库 `ThreadingHTTPServer` JSON API。

## 2. 关键工程机制

### 2.1 等价类归并与乱序不变性

同一台窑车在轨道传感器、装坯工位与人工调度台可能以不同别名出现（如 `KC-101`、`car_101`、`窑车101`）。`kiln_delta_ingestor` 利用并查集构造规范主车号映射，并在合并同一车号的多个增量记录时，按 `(logical_seq, updated_ts, event_id)` 字典序择优覆盖、对温区标签与别名集合执行去重排序，从而确保任意输入排列产生完全一致的规范文档。

### 2.2 半开检修与崩裂禁用窗

修窑档期与棚板崩裂封锁窗统一校验 `start_ts < end_ts`，判定函数为 `start_ts <= query_ts < end_ts`。相邻窗口 `[t0, t1)` 与 `[t1, t2)` 在分界点 `t1` 归属右侧窗口，避免重复计费或边界漏拦截。

### 2.3 双缓冲世代切换与缓存广播失效

`kiln_epoch_db` 使用 SQLite `journal_mode=WAL` 与 `BEGIN IMMEDIATE` 写锁。任何发布（`publish`）或回滚（`rollback`）都必须携带 `expected_epoch`，与数据库内 `current_epoch` 精确匹配；不匹配则立即回滚事务并拒绝过期写入。切换成功后生成新 `config_hash`，由 `car_gen_controller` 触发 `firing_zone_inv_idx`、`car_slot_retriever`、`tunnel_audit_store` 的缓存版本号更新与旧世代条目清空。

### 2.4 数值稳定排序与批不变性

在 `kiln_yield_ranker` 中，Softmax 与 LogSumExp 先减去局部最大 logit `m = max(logits)`，有效避免 `±500` 量级输入触发上溢或下溢。对于变长烧成曲线多点温度序列，批处理路径对每条样本单独应用 `valid_mask` 掩码并在样本内部独立完成特征归约与打分，绝不跨样本共享归一化统计量，从而保证单条推理与混长短拼批结果一致（绝对误差 `< 1e-6`）。
