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
- **核心原因码**：`HIGH_ALKALI_GLASS_BLOCKED`、`CEMENT_ALKALI_GLASS_BLOCKED`、`SALINE_ALKALI_GLASS_BLOCKED`、`PET_HYDROLYSIS_RISK`、`COLLAPSIBLE_LOESS_MODULUS_GUARD`、`OOD_ENERGY_REJECTED`、`LOW_CONFIDENCE_OOD_REJECTED`、`LEDGER_DISK_DEGRADED`。
