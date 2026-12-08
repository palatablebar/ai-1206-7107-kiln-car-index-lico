> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# Kiln Car Index (`kiln_car_index`)

面向日用瓷隧道窑窑车装烧档期检索与耐火棚板崩裂紧急撤单回滚的纯 Python 3.11 标准库后端服务（端口 `19607`）。

## 核心能力

- **增量流归并（`kiln_delta_ingestor`）**：解析隧道窑窑车位、烧成温区与装坯重量增量流，基于等价类并查集归并同一窑车的多个别名标识，保证乱序增量事件合并结果严格一致。
- **温区与耐火板倒排索引（`firing_zone_inv_idx`）**：构建烧成带温度曲线、氧化/还原气氛与耐火棚板规格倒排索引段，严格绑定 `config_hash` 世代视图。
- **耐火板崩裂撤单（`batts_spall_revoker`）**：登记推板与耐火棚板崩裂紧急撤单墓碑，采用严格半开 `[start, end)` 区间管理修窑与禁用档期窗，防止边界重叠或遗漏。
- **异构两路检索与 RRF 融合（`car_slot_retriever`）**：结合温区曲线匹配与坯体密度兼容性两路得分，采用倒数秩融合（RRF）消除跨尺度垄断并过滤半开禁用窗。
- **数值稳定良率排序（`kiln_yield_ranker`）**：采用局部极值平移 LogSumExp/Softmax 稳定处理 `±500` 极端 logits，并对变长烧成曲线传感器序列实施单样本独立掩码归约，保证批不变性（误差 `<1e-6`）。
- **双缓冲世代控制与回滚（`car_gen_controller` + `kiln_epoch_db`）**：基于 SQLite WAL `BEGIN IMMEDIATE` 单调世代锁实现原子切换与回滚，拒绝陈旧世代提交并级联失效下游三模块缓存。
- **哈希链审计台账（`tunnel_audit_store`）**：维护 SHA-256 哈希链审计日志，绑定 `config_hash` 缓存，支持 `fsync + os.replace` 原子 JSON 导出。
- **离线评测台（`kiln_eval_harness`）**：计算 `Recall@k`、`MRR`、`NDCG@k`，显式安全处理空命中池、空相关集与全负样本分桶。

## 快速运行

### 运行单元测试

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

### 运行 CLI

```bash
PYTHONPATH=src python3 -m kiln_car_index.cli demo
PYTHONPATH=src python3 -m kiln_car_index.cli degraded
PYTHONPATH=src python3 -m kiln_car_index.cli publish --events sample_data/kiln_delta_events.json
PYTHONPATH=src python3 -m kiln_car_index.cli search --zone firing_1280 --atmosphere reduction --density 2.42 --ts 1735695000
PYTHONPATH=src python3 -m kiln_car_index.cli rollback --expected-epoch 2 --target-epoch 1 --reason "batts_spall"
```

### 启动 HTTP 服务

```bash
PYTHONPATH=src python3 -m kiln_car_index.server --host 0.0.0.0 --port 8000
```

### Docker Compose 启动

```bash
docker compose up --build
```

容器内监听 `8000`，宿主机映射端口 `19607:8000`。

## 目录结构

- `configs/`：索引策略与隧道窑窑车种子档案
- `docs/`：`SPEC.md` 契约规范与 `DESIGN.md` 架构设计
- `sample_data/`：窑车增量事件流、耐火棚板崩裂撤单、离线评测查询样本
- `src/kiln_car_index/`：纯标准库后端包与 8 个独立功能子包
- `tests/`：8 个模块单元测试及端到端回归测试
