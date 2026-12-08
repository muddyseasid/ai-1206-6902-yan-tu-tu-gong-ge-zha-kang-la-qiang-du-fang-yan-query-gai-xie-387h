> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 岩土工程土工格栅抗拉强度方言查询改写与耐碱词典灰度

基于 Python 3.11 纯标准库构建的岩土工程土工格栅检索词改写与耐碱合规核验服务。系统面向路基施工员输入的工地口语、混排全角与单位检索词，生成双向经编模量等价改写集合，并在高碱或湿陷性土层环境下执行耐碱灰度仲裁与阻断凭证签发。

## 核心能力

- **方言与多字节偏移扫描 (`grid_term_scanner`)**：清理全角数字符号、零宽字符与组合变音符，精确还原每个词元在原始检索串中的字符切片位置。
- **抗拉强度物理量纲归一 (`tensile_unit_norm`)**：将 `kN/m`、`N/mm`、`MPa`、`tf/m`、`lbf/ft`、`kgf/cm` 统一换算至 `kN/m` 与标准抗拉等级，推导 2% / 5% 应变割线模量及单双向等价编码。
- **聚合物同义图消环改写 (`polymer_syngraph`)**：对玻纤 (`EGA`)、钢塑 (`GSB`)、涤纶 (`PET`)、聚丙烯 (`PP`)、玄武岩 (`BGA`) 别名网络执行 Tarjan 强连通分量缩并，消除循环同义边并生成 DAG 等价改写集。
- **高碱土层与灰度优先级仲裁 (`alkali_gray_policy`)**：按「手动禁用 > 灰度生效 > 基线策略」确定性仲裁，在高碱石灰土、水泥稳定层、盐渍土及湿陷性黄土环境下阻断不耐碱材质并生成替代凭证。
- **概率校准与分布外拒识 (`geogrid_score_cal`)**：采用平移 LogSumExp 与温度缩放（降低 ECE）稳定计算极端分值（`±500`），并结合自由能门限拦截分布外噪声查询。
- **耐碱词典灰度发布与缓存失效 (`geogrid_dict_hub`)**：基于 SQLite WAL 与乐观锁事务管理词典灰度发布、全量转正与回切，并在配置指纹 `config_hash` 变更时传播失效下游缓存。
- **查询级灰度选流与人工禁令存续 (`QueryGrayRouter` + `manual_bans`)**：按查询标识 SHA-256 确定性分桶决定哪些查询先用新版，未命中桶的查询按基线版本快照复现旧版；人工禁令持久化于 `manual_bans` 表，新灰度、转正与回切均全量携带、绝不冲掉，重启后自动恢复并在两条选流路由上恒生效。
- **区间重叠冲突凭证与暂缓放行 (`alkali_gray_policy`)**：酸碱(pH)区间重叠时凭证写清冲突双方规则、生效层级（手动 300 > 灰度 200 > 基线 100）与重叠区间；跨层级按层级裁决，同层级精确度可分按精确键裁决，同层级同范围相反动作无法认定效力时置 `HOLD` 并暂缓放行。
- **凭证台账与原子落盘 (`grid_rewrite_ledger`)**：绑定 `config_hash` 缓存查询凭证，并通过临时文件写入、`fsync` 与 `os.replace` 原子替换写入 JSON 台账（只读路径自动内存降级）；回滚或重启后 `reconcile_stale_vouchers` 按当前生效规则重算旧凭证的排序与拦截，签发 `RECOMPUTED` 凭证并将旧凭证标记 `SUPERSEDED` 保留谱系。
- **离线召回核验探针 (`geogrid_bench_eval`)**：计算 `Recall@k`、`MRR` 与阻断 `F1`，显式区分空评测集、空相关集与零正样本桶状态。

## 快速运行

```bash
# 运行全部单元测试
PYTHONPATH=src python3 -m unittest discover -s tests -p "test_*.py" -v

# 运行常规路基查询与灰度发布演示
PYTHONPATH=src python3 -m geotextile_spec_query.cli demo

# 运行脏数据偏移/极值分值/OOD拒识/空集评测退化场景
PYTHONPATH=src python3 -m geotextile_spec_query.cli degraded

# 单条检索改写与高碱阻断核验（不传 --gray-bucket 时按 --query-id/查询串确定性哈希分桶）
PYTHONPATH=src python3 -m geotextile_spec_query.cli rewrite \
  --query "双项波纤格栅 50×50 kN/m 石灰土路基" \
  --soil lime_subgrade --ph 10.6 --query-id Q-2026-0001

# 回滚/重启后按当前生效规则重算台账中的失效旧凭证（--dry-run 仅预览）
PYTHONPATH=src python3 -m geotextile_spec_query.cli --db-path var/hub.sqlite3 --ledger-path var/ledger.json reconcile

# 启动标准库 HTTP JSON 服务（默认 8000 端口，Compose 映射 19402:8000）
PYTHONPATH=src python3 -m geotextile_spec_query.cli serve --host 0.0.0.0 --port 8000
```

新增治理接口：`POST /api/dict/gray-plan`（批量规划哪些查询先用新版）、`GET /api/dict/manual-bans`（仍生效人工禁令）、`POST /api/ledger/reconcile`（重算失效凭证，支持 `{"dry_run": true}`）；`POST /api/rewrite/execute` 响应新增 `gray_route`（桶/路由/实际规则指纹）与 `alkali_policy.interval_conflicts`（冲突双方、层级、重叠区间），效力存疑时 `alkali_policy.action="HOLD"`、`release_decision="HELD"` 且 `equivalent_specs` 为空。

## 容器运行

```bash
docker compose up --build -d
curl -s http://127.0.0.1:19402/healthz
curl -s http://127.0.0.1:19402/routes
```
