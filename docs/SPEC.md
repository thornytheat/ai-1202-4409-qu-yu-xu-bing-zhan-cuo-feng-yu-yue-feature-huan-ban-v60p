# 区域蓄冰站错峰预约特征换版接口约定

## 查询

请求使用 JSON 对象。`request_id` 在同一读者下唯一，完全相同的重试读取已签发回执。`subject` 关联同一次业务，`text` 是原始查询。`district`、`category` 可限制地区与合同温层，`demand_kw` 描述请求规格。`amount` 与 `limit` 为正整数。`from_request` 关联本读者同一业务的前序回执。

`at` 是 UTC Unix 秒，可省略。目录、词典和观测取当时版本。历史请求仍需通过现在的授权和禁令。目录条目、关闭令和有效期均使用 `[opens, closes)`。

## 目录与限制

一个目录条目由 `identifier`、`title`、`detail`、`source`、`district`、`category`、`tags`、`audience`、`opens`、`closes`、`capacity`、`demand_kw`、`quality`、`fallback`、`flags` 和 `partner` 给出。`sequence` 为来源端单调游标，`upsert` 替换条目，`withdraw` 保留游标并移出当前目录。`fallback` 的单位为 kW，在没有可用观测时使用。已列入检修的放冷阀和铭牌容量过小的站点剔除。

`POST /api/admin/stage` 使用 `draft, expected_generation, changes` 准备增量，`publish` 使用 `draft, effective_at` 签发，`restore` 使用 `target_generation, expected_generation, effective_at` 恢复旧内容并保留当前游标。相同编号和版本的相同操作可重试，提交到旧世代会得到 409。`restrictions` 用 `rules` 全量替换现行限制，包含 `kind, selector, subject, opens, closes, reason`。授权的 `subject` 为 `principal:role`，角色须出现在条目 `audience`。

## 检索与在线特征

主通道采用超额词频相对背景，只统计可见且通过准入的目录。第二候选来源为 `ordered_titles`。系统以 `weight / (rrf_floor + rank)` 合并两个通道，原始分数不跨通道直接比较。名次和平分按标识稳定打破。

`observations` 用 `rows` 追加 `surplus_kw`，包含 `identifier, field, sampled, received, schema, unit, value, origin`。`lexicon` 用 `entries` 提交 `source, target, priority, scope`。两者均带 `expected_generation` 与 `effective_at`。第 2 版使用 kW，第 1 版的 W 按 `legacy_factor` 转换。采样与交付两时刻都不晚于查询时才可用，并受 `feature_ttl` 约束。按采样时间及来源稳定选择最近快照。

## 签发与反馈

`cooling_schedule` 是最终列表，`selection` 是给园区冷站经理的业务摘要。`rejected` 给出过滤原因汇总，未授权条目不参与候选统计。`binding` 记录目录、词典、限制和观测版本。上游换版后旧回执返回 `edition_changed`，客户端以新请求编号重新查询。反馈字段为 `request_id, action_id, kind, item_id, note`，同一 `action_id` 可安全重试。

## 班次排序试验、回退与在途确认

错峰预约并行试行两种班次排序，试验名为 `shift_order`：`valley_first`（临近谷电班次优先，谷电标记在前，再按实测/兜底、富余与服务截止稳定排序）与 `margin_first`（富余裕量降序，优先保障加报负荷）。试验配置是 `experiments` 版本流，文档经 `POST /api/admin/experiment`（需要 `SEARCH_OPERATOR_KEY`）或 `python3 -m icebank load experiment <file>` 签发，字段为 `expected_generation, effective_at, name, status, assignment, variants[], fallback_order`；`status` 取 `active` 或 `rolled_back`（亦接受 `state`、`enabled`、`active`、`rolled_back` 等别名），变体可用 `active:false` 或 `withdrawn:true` 单独撤下。缺省文档内置上述两个等权方案。

请求可带字符串字段 `experiment` 指定变体名或排序键（如 `"valley_first"`），该字段进入请求指纹；省略时按 `sha256("shift_order:"+request_id)` 与变体权重确定性分桶，同一请求重试永远落同一方案。`baseline`/`control` 表示显式使用生产基线排序。回执的 `details.routing` 记录实际采用方案：`{name, variant, order, basis, label?, bucket?, active?}`，`basis` 取值 `request_override`、`hash_assignment`、`experiment_rolled_back`、`requested_variant_withdrawn`、`all_variants_withdrawn`、`request_control_baseline` 或 `experiment_not_configured`；`binding.query_editions.experiments` 同时记录裁决所用试验世代。

展示台账 `experiment_displays` 以 `(experiment, principal, request_id)` 为主键并 `INSERT OR IGNORE`，且只有缓存未命中、真正签发决策的路径写展示；同一笔请求的并发重试与重复回读只计一次展示。`GET /api/supply/experiment/report`（读者身份即可）与 `GET /api/admin/experiment/report`（操作员）按方案汇总去重展示数、履约数、反馈归属数与确认结论。

试验回退签发新一代 `rolled_back` 配置后，处理时刻之后的新预约不再使用任何撤下方案：分配返回 `variant:"baseline"`、`order` 为 `fallback_order`、`basis:"experiment_rolled_back"`，即使请求显式携带已撤下的变体也回落基线并在 routing 留依据。旧回执的 `routing` 冻结不变；旧回执的常规回读/重试仍按其余版本流的同一世代规则返回 `edition_changed`。

晚到的履约记录经 `POST /api/supply/fulfillment` 接入，字段为 `fulfillment_id, request_id, item_id?, kind?, happened?, note?`，同一 `(principal, fulfillment_id)` 可安全重试（载荷签名冲突返回 `fulfillment_conflict`）。该入口直接读取原回执且不做上游世代拦截，并把回执 `details.routing` 的 `experiment/variant/order` 冻结写入履约行；因此回退之后才到达的履约仍计入原回执采用的方案，汇总报表按冻结归属计数。既有 `POST /api/supply/feedback` 的动作行同样在 `extra` 中保存 `variant` 与 `experiment`。

当试验回退碰上在途预约加报负荷，服务不做整单重排，而是由 `POST /api/supply/confirm` 对旧回执中冻结的班次行做可确认性裁决，请求字段为 `confirmation_id?（缺省由载荷指纹派生）, request_id, item_id?, demand_kw?, amount?, at?, note?`。裁决固定使用回执行内的兼容千瓦证据与签发数量，并按确认时刻的目录快照、半开窗口、限制/授权重新核对：`catalog_present`、`window_half_open`、`restriction_clear`、`audience_authorized`、`cooling_nameplate_limit`（铭牌千瓦 ≥ 新需求）、`slot_capacity`、`amount_slots`、`surplus_insufficient`（回执冻结 `signals.value` ≥ 新需求，附 `available_kw/required_kw/margin_kw/source`）。全部通过返回 `decision:"confirmed", confirmable:true`；任一失败返回 `decision:"not_confirmable"` 与 `reason_codes`，绝不照旧硬确认。完整 `basis`（逐行逐检查的实际值/期望值）与 `original_scheme`、`trial_state` 持久化到 `confirmations` 台账，并可经 `GET /api/supply/confirmation?request_id=…` 回读；回执通过常规校验时也会附带最新 `confirmation` 与 `fulfillments` 轨迹。CLI 对应 `python3 -m icebank confirm <file>`、`python3 -m icebank fulfillment <file>`、`python3 -m icebank experiment-report`。
