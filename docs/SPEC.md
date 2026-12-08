# 接口与数学规格契约 (`geotextile_spec_query`)

## 1. 数据结构与字段契约

### 1.1 方言扫描与字符偏移映射 (`grid_term_scanner`)
- 输入：`raw_query: str`（支持含全角字符、零宽控制符 `\u200b..\u200f/\u2060/\ufeff`、组合音标及多字节 Emoji）。
- 输出：`ScanResult`
  - `normalized_query: str`：NFKC 折叠与连续空白归并后的文本。
  - `char_spans: list[CharSpan]`：每个规范化字符对应原始字符串的半开区间 `[orig_start, orig_end)`。
  - `tokens: list[ScannedToken]`：包含 `kind`（`POLYMER`/`DIRECTION`/`STRENGTH_PAIR`/`STRENGTH_SINGLE`/`UNIT`/`ELONGATION`/`THICKNESS`/`SOIL_HINT`）、`canonical_hint` 及 `original_slice == raw_query[orig_start:orig_end]`。

### 1.2 抗拉强度物理量纲归一 (`tensile_unit_norm`)
- 支持单位：`kN/m`、`N/mm`（1:1 等价 `kN/m`）、`tf/m`（`× 9.80665`）、`lbf/ft`（`× 0.014593902937206365`）、`kgf/cm`（`× 0.980665`）、`MPa`（基于 `Decimal` 精确换算：`kN/m = MPa × thickness_mm × coverage_ratio`）。
- 校验约束：`md_value > 0`；使用 `MPa` 时 `thickness_mm > 0` 且 `0 < coverage_ratio <= 1.0`；若指定 `elongation_pct`，需满足 `0 < elongation_pct <= 100.0`。
- 标准档位对齐：`[25, 30, 40, 50, 60, 80, 100, 120, 150, 200]` (`kN/m`)。
- 经编割线模量估算：`modulus_2pct_kn_m = md_kn_m × r_2`，`modulus_5pct_kn_m = md_kn_m × r_5`（经编双向默认附加 `+0.06 / +0.05` 刚度系数，上限 `0.95 / 0.99`）。

## 2. 数学公式与数值容限

### 2.1 平移 LogSumExp 与温度缩放 Softmax (`geogrid_score_cal`)
给定候选分值向量 $z = (z_1, \dots, z_n)$ 与校准温度 $T > 0$：
$$m = \max_i \frac{z_i}{T}, \quad \text{LSE}_T(z) = m + \ln \sum_{i=1}^n \exp\left(\frac{z_i}{T} - m\right)$$
$$p_i(z; T) = \frac{\exp(z_i / T - m)}{\sum_{j=1}^n \exp(z_j / T - m)}$$
- 数值容限：相对高精度参考实现，任意 `|z_i| <= 1e4` 的极端输入无 `NaN`/`Inf`，概率总和误差 $|\sum_i p_i - 1.0| < 10^{-6}$。

### 2.2 自由能分布外拒识与预期校准误差 (ECE)
- 自由能定义：$E(z; T) = -T \cdot \text{LSE}_T(z)$。当 $E(z; T) > \tau_{\text{energy}}$（默认 `-1.8`）或 $\max_i p_i < p_{\min}$（默认 `0.42`）时，置 `ood_rejected = True` 并清空改写输出。
- ECE 分桶公式（跳过空桶 $B_b = \emptyset$）：
  $$\text{ECE} = \sum_{b=1}^{B} \frac{|B_b|}{N} \left|\text{acc}(B_b) - \text{conf}(B_b)\right|$$

### 2.3 离线召回与阻断评测 (`geogrid_bench_eval`)
- 对单条样本 $q$，仅当 `relevant_specs` 非空时计入 `Recall@k` 与 `MRR`：
  $$\text{Recall@}k(q) = \frac{|\text{Top}_k(q) \cap R_q|}{|R_q|}, \quad \text{RR}(q) = \frac{1}{\min \{r \le k \mid \text{pred}_r \in R_q\}}$$
- 退化状态码：`EMPTY_EVAL_SET`（0 条输入）、`EMPTY_RELEVANT_SKIPPED`（单条无相关标注）、`PARTIAL_EMPTY_RELEVANT`（混合空相关样本）、`ZERO_POSITIVE_GROUND_TRUTH`（整批无正样本标注）。

## 3. 状态迁移与故障原因码
- **词典发布状态机 (`geogrid_dict_hub`)**：`BASELINE` ↔ `CANARY` → `ROLLBACK`，每次变更必须携带当前 `expected_version`，冲突返回 `STALE_VERSION_CONFLICT`（HTTP 409）。
- **人工禁令持久治理层 (`manual_bans` 表)**：人工禁令按 `rule_id` 幂等 upsert，独立于词典版本存续；`publish_canary` / `promote_to_baseline` / `rollback_to_baseline` 均把当前 `enabled` 且在生效时间窗内的人工禁令合并进新版本载荷 `manual_overrides` 并叠加到仲裁规则集；进程重启时从 SQLite 表与生效版本载荷双重恢复。人工层在灰度选流的两条路由（新版 / 旧版复现）上都参与仲裁。
- **查询级灰度选流 (`QueryGrayRouter`)**：桶值 `bucket = sha256(salt|query_id 或原始查询串)[:8] mod 100`（显式 `gray_bucket` 优先），同查询任意进程/重启结果一致。`CANARY pct>0` 时 `bucket < pct` → `NEW_CANARY`（使用当前灰度版本），否则 `BASELINE_FALLBACK`（按 `baseline_version_seq` 版本快照复现旧版同义图与策略，灰度层强制关闭）；`BASELINE pct=100` → `FULL_RELEASE`；`ROLLBACK` → `ROLLBACK_CURRENT`。选流只决定词典版本，不决定人工禁令效力。
- **酸碱区间重叠仲裁**：对同时命中的规则两两计算 pH 区间交集 `[max(min_ph), min(max_ph)]`，输出 `IntervalConflictRecord`（冲突双方 `ConflictParty` 含 `rule_id/tier/tier_level/action/min_ph/max_ph/soil_env/polymer/source`、重叠区间、裁决依据）。层级不同 → `RESOLVED_BY_TIER`（高层级胜）；同层级精确度（精确土层、窄区间）可分 → `RESOLVED_BY_PRECISION`；同层级同范围且动作相反 → `UNRESOLVED_SAME_LEVEL`，且当该冲突位于最高生效层级时终裁为 `PolicyAction.HOLD`（`release_decision=HELD`，清空改写输出，签发带冲突审计的暂缓凭证）。
- **凭证重算 (`grid_rewrite_ledger` + orchestrator)**：`RewriteVoucher` 绑定 `config_hash` 并留存 `query_id/soil_env_ctx/soil_ph_ctx/gray_bucket/route/rule_config_hash/voucher_status(ACTIVE|RECOMPUTED|SUPERSEDED)/release_decision(RELEASED|HELD)/interval_conflicts/lineage`。回滚包装器与编排器重启时调用 `reconcile_stale_vouchers()`：对 `config_hash != active` 且未被取代的旧凭证，按留存上下文重走扫描-归一-同义图-选流-仲裁-校准流水线，签发 `RECOMPUTED` 新凭证并将旧凭证置 `SUPERSEDED`（`lineage.recomputed_from/superseded_by` 互链）；支持 `dry_run` 预览。HTTP `POST /api/ledger/reconcile`（别名 `/api/ledger/recompute`）、`POST /api/dict/gray-plan`、`GET /api/dict/manual-bans`，CLI `reconcile` 与 `dict manual-bans`。
- **核心原因码**：`HIGH_ALKALI_GLASS_BLOCKED`、`CEMENT_ALKALI_GLASS_BLOCKED`、`SALINE_ALKALI_GLASS_BLOCKED`、`PET_HYDROLYSIS_RISK`、`COLLAPSIBLE_LOESS_MODULUS_GUARD`、`OOD_ENERGY_REJECTED`、`LOW_CONFIDENCE_OOD_REJECTED`、`LEDGER_DISK_DEGRADED`、`ACID_ALKALI_INTERVAL_CONFLICT_HOLD`、`STALE_VERSION_CONFLICT`。
