# 区域蓄冰站错峰预约特征换版的数据处理

- 领域 AI/ML / 搜索与推荐

## 功能模块

| 模块 | 操作 | 对外入口 | 核心文件 | 测试 |
|---|---|---|---|---|
| M1 词典与上下文 | 输入“移峰出冷”，查找当前有效叫法“蓄冰放冷”并保留位置。 | lexicon | `src/icebank/load_intent/contracts.py` `src/icebank/load_intent/phrases.py` `src/icebank/load_intent/service.py` | `tests/test_load_intent.py` |
| M2 目录增量与签发 | 调峰值班员隔离坏行，签发或恢复蓄冰站错峰放冷预约相关名册。 | stage、publish、restore | `src/icebank/dispatch_windows/contracts.py` `src/icebank/dispatch_windows/changes.py` `src/icebank/dispatch_windows/service.py` | `tests/test_dispatch_windows.py` |
| M3 准入和限制 | 已列入检修的放冷阀和铭牌容量过小的站点剔除。窗口与限制版本按请求时刻读取。 | restrictions | `src/icebank/demand_limits/contracts.py` `src/icebank/demand_limits/eligibility.py` `src/icebank/demand_limits/service.py` | `tests/test_demand_limits.py` |
| M4 候选发现 | 在可见条目上构建倒排表，结合当前业务的第二个候选来源。 | supply | `src/icebank/plant_discovery/contracts.py` `src/icebank/plant_discovery/matching.py` `src/icebank/plant_discovery/service.py` | `tests/test_plant_discovery.py` |
| M5 特征兼容 | 按采样和到达双时点读取富余千瓦，并提供明确的目录兜底。 | observations | `src/icebank/capacity_bridge/contracts.py` `src/icebank/capacity_bridge/history.py` `src/icebank/capacity_bridge/service.py` | `tests/test_capacity_bridge.py` |
| M6 业务裁决 | 按照目录、匹配证据和实测信号编排兼容单位换版的供冷预约时段。 | supply | `src/icebank/tariff_schedule/contracts.py` `src/icebank/tariff_schedule/selection.py` `src/icebank/tariff_schedule/service.py` | `tests/test_tariff_schedule.py` |
| M7 签发和回读 | 生成兼容单位换版的供冷预约时段的可追溯摘要，根据实时生效版本校验反馈与回读。 | receipt、feedback | `src/icebank/cooling_offer/contracts.py` `src/icebank/cooling_offer/audit.py` `src/icebank/cooling_offer/service.py` | `tests/test_cooling_offer.py` |
| M8 班次排序试验与在途确认 | 两种班次排序灰度、版本化回退、展示并发去重、晚到履约按原回执方案归属，以及回退叠加在途加报负荷时的旧建议可确认裁决。 | supply、confirm、fulfillment、experiment-report | `src/icebank/experiments/contracts.py` `src/icebank/experiments/service.py` `src/icebank/tariff_schedule/selection.py` `src/icebank/cooling_offer/confirmation.py` `src/icebank/cooling_offer/fulfillment.py` | `tests/test_experiment_shift.py` |

## 边界与回归验证

| 编号 | 场景 | 常见错误 | 处理方式 | 实现 | 用例 |
|---|---|---|---|---|---|
| TRAP-19 | 同一短语有多个词条 | 解析顺序左右最终词 | 显式优先级和稳定平局规则 | `src/icebank/load_intent/service.py` | `tests/test_load_intent.py::TestGlossary::test_competing_rules_have_deterministic_priority` |
| TRAP-23 | 相邻窗口共用边界 | 边界时刻重复放行 | 按半开区间读取有效窗口 | `src/icebank/demand_limits/eligibility.py` | `tests/test_demand_limits.py::TestEligibility::test_adjacent_windows_are_half_open` |
| TRAP-26 | 两位审核员准备同一版增量 | 迟到签发覆盖新目录 | 发布时比较目录世代 | `src/icebank/dispatch_windows/service.py` | `tests/test_dispatch_windows.py::TestEdition::test_concurrent_review_cannot_overwrite_newer_generation` |
| TRAP-35 | 准入条件过滤全部候选 | 空候选仍计算相关性或回退旧结果 | 掩码后无结果直接返回原因 | `src/icebank/plant_discovery/service.py` | `tests/test_service_entry.py::TestBusinessEntry::test_rollback_must_not_resurrect_suspended_result` |
| TRAP-42 | 特征已采集但请求时尚未交付 | 事后看到的读数改变历史顺序 | 同时检查采样与接收时刻 | `src/icebank/capacity_bridge/history.py` | `tests/test_capacity_bridge.py::TestSignal::test_future_and_late_arrival_never_enter_early_decision` |
| TRAP-43 | 可见目录为空或没有相关条目 | 空集上错误打分 | 为全过滤与无召回分别编码 | `src/icebank/plant_discovery/service.py` | `tests/test_plant_discovery.py::TestRecall::test_empty_corpus_and_zero_relevant_terms_are_distinct` |
| TRAP-45 | 混用全角标识、组合重音与符号 | 替换时偏移落在相邻词 | 每个词保留原文位置范围 | `src/icebank/load_intent/phrases.py` | `tests/test_load_intent.py::TestGlossary::test_original_offsets_with_fullwidth_and_combining_mark` |
| TRAP-50 | 两个通道原始分数尺度不同 | 原始分值较大的路线盖过其他候选 | 按名次融合并用固定输入对账 | `src/icebank/plant_discovery/matching.py` | `tests/test_plant_discovery.py::TestRecall::test_reciprocal_rank_resists_raw_score_scale` |
| TRAP-53 | 无关的长查询和当前请求混跑 | 跨请求状态影响当前分数 | 每个查询用自己的词集合与上下文 | `src/icebank/plant_discovery/service.py` | `tests/test_plant_discovery.py::TestRecall::test_prior_query_does_not_change_scores_for_current_request` |
| TRAP-54 | 更新词典、目录或权限后继续使用旧回执 | 新版本仍返回旧候选或旧证据 | 为索引键和回执绑定上游版本 | `src/icebank/cooling_offer/audit.py` | `tests/test_cooling_offer.py::TestReceipt::test_stale_receipt_rejected_even_on_repeat` |
| TRAP-55 | 同一笔请求并发重试 | 每次重试都写一条展示，试验计数被放大 | 回执按 `(读者,request_id)` 缓存，展示台账按 `(试验,读者,request_id)` 主键 `INSERT OR IGNORE` | `src/icebank/experiments/service.py` `src/icebank/storage.py` | `tests/test_experiment_shift.py::TestShiftOrderTrial::test_concurrent_retries_of_one_request_count_display_once` |
| TRAP-56 | 试验回退后新请求仍被分到撤下的排序 | 回退只改报表不改分配，或显式 `experiment` 覆盖复活旧方案 | 分配按处理时刻读取试验世代，`rolled_back`/变体撤下一律回落基线并在 routing 留 `basis` | `src/icebank/experiments/service.py` `src/icebank/tariff_schedule/selection.py` | `tests/test_experiment_shift.py::TestShiftOrderTrial::test_rollback_withdraws_scheme_for_new_appointments_but_keeps_old_attribution` |
| TRAP-57 | 回退后才到达的履约记录 | 按当前试验配置重新归属，历史方案计数被改写 | 履约接入直接读原回执冻结的 `details.routing`，归属列落库后只按冻结值汇总 | `src/icebank/cooling_offer/fulfillment.py` | `tests/test_experiment_shift.py::TestShiftOrderTrial::test_late_fulfillment_after_rollback_still_counts_original_scheme` |
| TRAP-58 | 回退碰上在途预约加报负荷：整单重排错过临近谷电班次，照旧确认又供不上 | 要么盲目重排丢失旧班次，要么不核容量硬确认 | 固定旧回执班次行与冻结千瓦，按新负荷逐项复核铭牌/实测裕量/窗口/授权/名额，结论与数值依据写入确认台账和回执 | `src/icebank/cooling_offer/confirmation.py` `src/icebank/desk.py` | `tests/test_experiment_shift.py::TestShiftOrderTrial::test_confirm_infeasible_added_load_leaves_numeric_basis_in_receipt` `tests/test_experiment_shift.py::TestShiftOrderTrial::test_confirm_still_feasible_after_rollback_preserves_old_valley_shift` |

版本、金额和数量均以响应中的来源数据复核。单候选倒排分数与解析式对账，放大一路分数后名次融合结果须保持稳定。
