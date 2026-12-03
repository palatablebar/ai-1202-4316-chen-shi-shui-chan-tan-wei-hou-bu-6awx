# 晨市水产批量候补邀约单（water-vendors-early-20261202）

- 批次时刻：2026-12-02 09:30 CST
- 全批固定版号：edition=3（回退旧版后同一版做似然比召回与排位）
- 策略：power_priority_registration_tiebreak（高用电户优先，同权重按登记先后；容量不足改派或留空）

## 邀约明细（按登记先后）

| 登记# | 商贩 | 规模/用电 | 摊位 | 档位 | 邀约时段 | 时长 | 处置 | 说明 |
|---|---|---|---|---|---|---|---|---|
| 1 | 陈记小鱼档 | small/300W | east-drain-secondary | 东排乙档 排水摊位 | 10:05-11:05 | 60分钟 | INVITED_REASSIGNED | 首选摊 east-drain-primary 的早档容量已被本批前序邀约/批前占用锁定，按召回排位改派至 east-drain-secondary。 |
| 2 | 江姐鱼行 | medium/950W | — | — | — | — | 留空：BATCH_CAPACITY_EXHAUSTED | 候选摊在批内时段均无法满足清场间隔与最短租时，按规则留空。 |
| 3 | 阿娣贝壳 | small/620W | south-dry-shell | 西角高台贝壳档 无水 | 10:05-11:05 | 60分钟 | INVITED | 按统一版似然比排位与登记次序排出最早可行时段。 |
| 4 | 海盛大宗水产 | large/1500W | east-drain-primary | 东排甲档 专用排水早档 | 10:50-13:50 | 180分钟 | INVITED | 高用电户在优先主张顺序中最先锁定其可行档位。 |
| 5 | 老周贝类 | small/500W | south-dry-shell | 西角高台贝壳档 无水 | 11:13-12:13 | 60分钟 | INVITED | 按统一版似然比排位与登记次序排出最早可行时段。 |

## 错单（单独退回）

- `bo-o6-bad-order`：INTEGER_OUT_OF_RANGE（字段 power_w）

## 摊档时段台账（含批前已占与清场间隔）

### east-drain-full
- 批前已占 `prebook-owner-full`：07:00-18:00
### east-drain-primary
- 批前已占 `prebook-owner-primary`：08:00-10:30
- 本批邀约 `bo-o2-big-late`：10:50-13:50
### east-drain-secondary
- 本批邀约 `bo-o1-small-early`：10:05-11:05
### south-dry-shell
- 本批邀约 `bo-o4-shell-corner`：10:05-11:05
- 本批邀约 `bo-o5-shell-late`：11:13-12:13

## 召回范围排除

- 封档/撤回不进召回：`east-sealed`（revision 2，回退后墓碑保留）
- 批前已占台账：`east-drain-full`（邀约与该占用之间保留清场余量）
- 批前已占台账：`east-drain-primary`（邀约与该占用之间保留清场余量）

## 汇总

有效单 5；出邀约 4（改派 1）；留空 1；错单 1；用摊：east-drain-primary, east-drain-secondary, south-dry-shell。

> 对照：纯登记 FIFO 基线会让最早登记的小户拿走东排甲档唯一早档、使高用电大户海盛无摊可排；本计划按工单优先保护高用电户并把早登记小户改派乙档。
