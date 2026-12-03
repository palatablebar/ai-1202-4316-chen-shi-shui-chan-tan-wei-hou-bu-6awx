# 晨市水产摊位候补业务模块与运行约束

领域 AI/ML · 搜索与推荐

## 功能模块

| 序号 | 模块 | 职责 | 实现 | 测试 |
|---|---|---|---|---|
| M1 | 来源登记 | 按来源编号和修订号记录提交，隔离格式异常及同版冲突。 | `src/fishstalls/stall_openings/service.py`、`src/fishstalls/stall_openings/manifest.py` | `tests/test_intake.py` |
| M2 | 在线发布 | 事务提交当前索引、词典与授权指纹。撤回与收紧授权跨回滚保留。 | `src/fishstalls/market_sessions/service.py`、`src/fishstalls/market_sessions/reconcile.py` | `tests/test_edition.py` |
| M3 | 查询理解 | 按生效窗口解读词典，以原文字符区间提供改写证据。 | `src/fishstalls/vendor_profile/service.py`、`src/fishstalls/vendor_profile/rewrite.py` | `tests/test_query.py` |
| M4 | 多路检索 | 先检验可见范围，再融合文本倒排与第二条检索路径。 | `src/fishstalls/stall_neighborhood/service.py`、`src/fishstalls/stall_neighborhood/postings.py` | `tests/test_recall.py` |
| M5 | 业务裁决 | 把候选裁决为可接受或排除，记录业务依据和必要的数值。 | `src/fishstalls/mutual_offer/service.py`、`src/fishstalls/mutual_offer/offer_rules.py` | `tests/test_policy.py` |
| M6 | 线上事件 | 把停用、授权、观测和预约事件绑定在对象修订与生效时刻上。 | `src/fishstalls/host_acceptance/service.py`、`src/fishstalls/host_acceptance/fold.py` | `tests/test_events.py` |
| M7 | 响应记录 | 记载查询序号与裁决，产生可对账的结果及操作证据。 | `src/fishstalls/standby_invite/service.py`、`src/fishstalls/standby_invite/present.py` | `tests/test_receipt.py` |
| M8 | 批量邀约排位 | 同一发布版内整批 LR 召回排位，按用电优先/登记兜底做跨单摊档分配、清场与最短租时排布、改派/留空、错单隔离。 | `src/fishstalls/batch_invite/`（`service.py`、`planner.py`、`scheduling.py`、`contracts.py`）、`desk.py::lookup_many/batch_invite` | `tests/test_batch_invite.py`、`scripts/run_batch_scenario.py` |

## 运行约束与回归验证

| 编号 | 边界情形 | 处理 | 实现 | 测试 |
|---|---|---|---|---|
| TRAP-14 | 来源键和修订号一致但内容冲突 | 这组记录隔离并保留行号 | `src/fishstalls/stall_openings/manifest.py` | `tests/test_intake.py::TestIntake::test_conflicting_source_revision` |
| TRAP-23 | 服务到期时刻重复计算 | 按半开区间剔除已过期记录 | `src/fishstalls/stall_neighborhood/contracts.py` | `tests/test_recall.py::TestRecall::test_expiry_is_half_open` |
| TRAP-26 | 两次发布争用在线版号 | 比较当前版号后拒绝过期提交 | `src/fishstalls/market_sessions/service.py` | `tests/test_edition.py::TestEdition::test_stale_release_rejected` |
| TRAP-35 | 当前用户整批候选均被屏蔽 | 安全返回空结果和有效计数 | `src/fishstalls/stall_neighborhood/service.py` | `tests/test_recall.py::TestRecall::test_all_masked_returns_empty` |
| TRAP-42 | 较新的观测值提前进入历史请求 | 仍以请求时间过滤特征事件 | `src/fishstalls/host_acceptance/fold.py` | `tests/test_events.py::TestLiveSignals::test_future_reading_cannot_reach_earlier_lookup` |
| TRAP-43 | 没有正向检索证据 | 返回证据不足，覆盖率为零 | `src/fishstalls/standby_invite/present.py` | `tests/test_receipt.py::TestReceipt::test_empty_result_has_zero_coverage_and_a_named_outcome` |
| TRAP-45 | 兼容字符改变归一化长度 | 改写位置可回到原文字符区间 | `src/fishstalls/vendor_profile/contracts.py` | `tests/test_query.py::TestQuery::test_original_offsets_survive_unicode_expansion` |
| TRAP-50 | 两条召回路径分数级差过大 | 采用秩融合，缩放后排序一致 | `src/fishstalls/stall_neighborhood/postings.py` | `tests/test_recall.py::TestRecall::test_rank_fusion_is_invariant_under_channel_scaling` |
| TRAP-53 | 同批次其余请求有不同长度 | 按请求独立构造和裁决候选 | `src/fishstalls/standby_invite/service.py` | `tests/test_receipt.py::TestReceipt::test_mixed_batch_matches_single_request` |
| TRAP-54 | 词典更新时旧检索条目被复用 | 联动更新各阶段版本与输入指纹 | `src/fishstalls/market_sessions/service.py` | `tests/test_receipt.py::TestReceipt::test_revision_invalidates_every_stage_and_returns_from_new_process` |

## M8 批量邀约排位的业务边界

工单 `sample_data/batch-invitations.json` 用五摊六单复现东排排水早档的争夺，并由 `scripts/run_batch_scenario.py` 端到端重放（登记→旧版发布→批前占用→封档换典→回退旧版→批量邀约）。对应回归在 `tests/test_batch_invite.py`：

| 边界情形 | 处理 | 测试 |
|---|---|---|
| 纯登记 FIFO 让最早小户占住高用电大户唯一可行的排水早档 | 产出 `fifo_baseline` 对照；主策略按功率优先主张，大户锁定甲档 10:50-13:50 | `TestBatchInvitationScenario::test_fifo_baseline_reproduces_the_small_vendor_steals_scarce_stall` |
| 先照顾高用电户后，最早登记小户可能等不到 | 首选被占时按 LR 排位改派乙档 10:05-11:05，标记 `INVITED_REASSIGNED` | `test_narrative_allocation_matches_work_order` |
| 同摊邀约清场时间与最短租时 | 贝壳两单在 D 档连排 10:05-11:05 与 11:13-12:13，间隔恰为 8 分钟 `clean_buffer`，每单不少于 `min_hours` | `test_narrative_allocation_matches_work_order`、`TestSchedulerAndPlannerUnits::test_earliest_turn_enforces_buffer_minimum_and_half_open_touch` |
| 时段容量不足 | 950W 中户唯一可行的甲档早档被大户占用且无替代，显式留空 `BATCH_CAPACITY_EXHAUSTED` | `test_narrative_allocation_matches_work_order`、`test_priority_greedy_protects_high_power_and_reassigns_early_small` |
| 批前已占或封档摊位进召回 | 批前全天占用的丙档只留台账不发邀约；封档丁档回退后墓碑保留、不在当前版行集合 | `test_pre_batch_occupied_and_sealed_stalls_never_receive_invites` |
| 切版回退旧版时全批版本一致 | 六单回执 `versions` 全部为回退后版号 3，旧词典目标无「复核」泄漏 | `test_whole_batch_uses_one_rolled_back_edition_for_lr_and_ranking` |
| 错单单独退回 | 负功率订单以 `INTEGER_OUT_OF_RANGE` 错误信封退回，其余五单正常出回执并落库 | `test_bad_order_is_returned_separately_and_good_receipts_are_persisted` |
| 现有 `/batch` 语义不被破坏 | 不带分配标志时仍只返回 `decisions/edition`，冲突仍整批原子回滚 | `test_existing_batch_endpoint_without_allocation_flag_keeps_legacy_shape`（另见 `test_receipt.py::test_invalid_batch_is_atomic`） |
| HTTP/CLI/脚本三条入口 | `/api/match-stall/batch`（`allocate`）、`/api/match-stall/batch-invite`、`batch-invite` CLI、场景脚本均可用 | `test_http_batch_allocation_and_dedicated_work_order_routes`、`test_cli_batch_invite_reads_work_order_file`、`test_scenario_runner_script_writes_plan_artifact` |

变动的完整示例在 `sample_data/stall-openings.json`。依次执行登记、发布、正常查询、线上事件、退化查询、增量发布及回滚，由 `demo` 在独立台账重放。批量邀约工单的完整重放见 `sample_data/batch-invitations.json` 与 `scripts/run_batch_scenario.py`。
