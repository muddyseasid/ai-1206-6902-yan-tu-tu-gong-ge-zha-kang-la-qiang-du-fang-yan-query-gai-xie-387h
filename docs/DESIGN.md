# 岩土工程土工格栅抗拉强度方言查询改写与耐碱词典灰度 设计文档

## 1. 项目定位与核心目标
- 应用领域：AI/ML - 搜索与推荐
- 工程定位：面向岩土工程路基施工检索场景，构建纯 Python 3.11 标准库驱动的多阶段查询改写、抗拉模量物理归一、高碱土层耐碱策略仲裁、分值校准拒识及 SQLite WAL 灰度版本控制服务。
- 目标场景：路基施工员与材料质检员输入含工地俗称、全角数字及混合应力单位的土工格栅检索词，系统输出双向经编模量等价改写集，并在石灰改良土、水泥稳定层、盐渍土及湿陷性黄土条件下生成高碱错配阻断凭证。

## 2. 系统模块划分与调用入口
| 子系统模块 | 核心职责 | 对外入口 | 核心实现 | 测试套件 |
|---|---|---|---|---|
| `grid_term_scanner` | 全角/零宽/组合字符清理与原文字符偏移还原 | `POST /api/query/scan` | `src/geotextile_spec_query/grid_term_scanner/service.py` | `tests/test_grid_term_scanner.py` |
| `tensile_unit_norm` | kN/m、MPa 与英制单位物理换算及经编模量推导 | `POST /api/tensile/normalize` | `src/geotextile_spec_query/tensile_unit_norm/service.py` | `tests/test_tensile_unit_norm.py` |
| `polymer_syngraph` | 聚合物同义图 Tarjan SCC 消环与等价改写展开 | `POST /api/rewrite/execute` | `src/geotextile_spec_query/polymer_syngraph/service.py` | `tests/test_polymer_syngraph.py` |
| `alkali_gray_policy` | 手动/灰度/基线三级优先级仲裁与高碱阻断凭证 | `POST /api/rewrite/execute` | `src/geotextile_spec_query/alkali_gray_policy/service.py` | `tests/test_alkali_gray_policy.py` |
| `geogrid_score_cal` | 温度缩放校准、平移 LogSumExp 与能量门限 OOD 拒识 | `POST /api/rewrite/execute` | `src/geotextile_spec_query/geogrid_score_cal/service.py` | `tests/test_geogrid_score_cal.py` |
| `geogrid_dict_hub` | 词典灰度/全量/回切、SQLite WAL 乐观锁与缓存失效 | `POST /api/dict/canary` | `src/geotextile_spec_query/geogrid_dict_hub/service.py` | `tests/test_geogrid_dict_hub.py` |
| `grid_rewrite_ledger` | 改写与阻断凭证台账、原子 JSON 替换落盘与指纹缓存 | `GET /api/ledger/vouchers` | `src/geotextile_spec_query/grid_rewrite_ledger/service.py` | `tests/test_grid_rewrite_ledger.py` |
| `geogrid_bench_eval` | Recall@k / MRR 与阻断 F1 离线评测及空集安全状态码 | `POST /api/eval/benchmark` | `src/geotextile_spec_query/geogrid_bench_eval/service.py` | `tests/test_geogrid_bench_eval.py` |

## 3. 关键边界条件与防错设计
| 边界场景 | 潜在风险 | 本项目设计策略 | 代码实现 | 验证测试 |
|---|---|---|---|---|
| 全角、零宽与组合变音符混排检索词 | NFKC 规范化导致词元偏移相对原文错位 | 切分字符簇并逐字符维护原始半开区间映射表，还原片段与原文逐字一致 | `src/geotextile_spec_query/grid_term_scanner/service.py` | `tests/test_grid_term_scanner.py::TestGridTermScanner::test_fullwidth_zero_width_offset_preservation` |
| 别名词典存在双向或传递循环边 | 递归/BFS 扩展改写陷入死循环或栈溢出 | 采用 Tarjan 强连通分量算法将同义环缩并为唯一代表元构成严格 DAG | `src/geotextile_spec_query/polymer_syngraph/service.py` | `tests/test_polymer_syngraph.py::TestPolymerSyngraph::test_tarjan_scc_collapses_cyclic_aliases` |
| 多条耐碱策略同时命中同材质与土层 | 仲裁结果受规则书写或加载顺序影响 | 以「手动禁用 > 灰度生效 > 基线」叠加规则精确度键做确定性排序并输出冲突记录 | `src/geotextile_spec_query/alkali_gray_policy/service.py` | `tests/test_alkali_gray_policy.py::TestAlkaliGrayPolicy::test_priority_arbitration_order_invariant` |
| 极端 logits (`±500`) 与分布外无关查询 | 指数上溢/下溢产生 NaN 或对噪声给出高置信放行 | 执行平移 LogSumExp/Softmax 防止溢出，结合温度缩放与自由能门限拒识 OOD 输入 | `src/geotextile_spec_query/geogrid_score_cal/service.py` | `tests/test_geogrid_score_cal.py::TestGeogridScoreCal::test_extreme_logits_shifted_logsumexp_stability` |
| 多管理员并发提交灰度发布或回切 | 陈旧版本覆盖已生效的高版本词典 | 在 SQLite `BEGIN IMMEDIATE` 事务内校验 `expected_version` 乐观锁并拒绝过期提交 | `src/geotextile_spec_query/geogrid_dict_hub/service.py` | `tests/test_geogrid_dict_hub.py::TestGeogridDictHub::test_optimistic_lock_rejects_stale_version` |
| 词典换版后下游缓存残留旧配置产物 | 改写与耐碱判定沿用旧版同义图或凭证 | 换版更新 SHA-256 `config_hash` 并同步清空同义图、耐碱策略与台账三模块缓存 | `src/geotextile_spec_query/geogrid_dict_hub/service.py` | `tests/test_geogrid_dict_hub.py::TestGeogridDictHub::test_version_change_propagates_cache_invalidation` |
| 离线评测集中存在空相关集或全负样本 | `0/0` 除零崩溃或全负桶呈现虚假高分 | 显式输出 `EMPTY_EVAL_SET`、`EMPTY_RELEVANT_SKIPPED` 与 `ZERO_POSITIVE_GROUND_TRUTH` 状态码 | `src/geotextile_spec_query/geogrid_bench_eval/service.py` | `tests/test_geogrid_bench_eval.py::TestGeogridBenchEval::test_empty_and_zero_positive_safety` |

## 4. 核心一致性与工程不变式
- **配置指纹与传播一致性**：`geogrid_dict_hub` 每次推进版本或回切均计算规范化 JSON 的 SHA-256 指纹 `config_hash`，并向 `polymer_syngraph`、`alkali_gray_policy` 和 `grid_rewrite_ledger` 传播缓存失效事件。下游任一模块若收到与自身缓存不一致的 `config_hash`，立即拒绝旧缓存并重算。
- **仲裁顺序无关与物理守恒**：`alkali_gray_policy` 在任意规则输入排列下产出相同终裁与冲突清单；`geogrid_score_cal` 保证任意有限输入下 Softmax 概率非负且求和误差 `< 1e-6`；`grid_rewrite_ledger` 采用同目录临时文件 `fsync` + `os.replace` 保证台账文件原子更新，遇不可写路径自动降级为内存缓冲并标记 `LEDGER_DISK_DEGRADED`。

## 5. 当前范围与运行边界
- 全程仅依赖 Python 3.11 标准库与本地 SQLite WAL 文件，离线断网环境可直接构建与运行。
- 已知非目标范围：不包含高维稠密向量嵌入模型推理与跨机分布式共识协调，候选初步打分由上游检索召回层传入或由本系统规则默认生成。
