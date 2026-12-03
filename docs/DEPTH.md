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

版本、金额和数量均以响应中的来源数据复核。单候选倒排分数与解析式对账，放大一路分数后名次融合结果须保持稳定。
