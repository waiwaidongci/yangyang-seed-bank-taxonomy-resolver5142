# 学名检索书签

研究员可以把一次学名检索的馆藏名次夹成书签，隔天接着翻，翻页规则如下。

## 动作

| 动作 | 作用 |
| --- | --- |
| `open-loan-bookmark`（别名 `create-search-bookmark`、`open-bookmark`） | 用一次检索冻结书签：记住当时命中的馆藏及其名次 |
| `turn-loan-bookmark-page`（别名 `turn-search-bookmark`、`next-bookmark-page`） | 翻到下一张新页 |
| `read-loan-bookmark-page`（别名 `read-search-bookmark-page`、`read-bookmark-page`） | 回读已翻过的页 |
| `loan-bookmark-status`（别名 `search-bookmark-status`、`bookmark-status`） | 查看游标、已翻页与是否到底 |

`open-loan-bookmark` 需要 `day`、`criteria`、`client`、`client_ref`，可选
`page_size`（1–200，默认 25）。同一 `client_ref` 重复提交返回原书签，输入不同则
返回 409 `bookmark_conflict`。书签按 `channel` 隔离。

## 翻页语义

- **只翻初次搜到的馆藏**：书签冻结开签时的完整命中名次。之后新入藏或新满足条件的
  馆藏不会进入这张书签，也不会改变名次。
- **按当天借样条件复查**：翻新页时，用请求 `day` 当天的活性检验、借样分组、库存与
  流通状态复查每个冻结馆藏。已不能借的跳过，继续向后补满一页。跳过是永久的，
  这些馆藏不会再出现在后续页。
- **翻到底就停**：冻结名次用尽即 `done`，`next_page` 为 `null`，不再生成新页。
- **并发只算一页**：同一书签多人同时翻开同一页，或断线后重试，只有一个事务推进游标；
  其余请求返回同一页并标记 `replayed`。翻页不依赖 `Idempotency-Key`。
- **回读留空**：回读已翻过的页时，停借的馆藏位置保留名次但候选人置为 `null`，
  不用后页馆藏回填；游标不动，下一页仍从翻页时的原处继续。

页响应包含 `slots`（按位置排列，关闭的位置为 `null`）、`ranks`、`skipped`
（新页跳过的数量）、`blanked`（回读时留空的数量）、`cursor`、`next_page` 与 `done`。

## 示例

```sh
python3 -m service --db state/demo.sqlite3 open-loan-bookmark --json '{
  "day": "2026-10-09", "page_size": 3,
  "criteria": {"name": "LYCOPERSICON lycopersicum", "group": "research", "quantity": 12},
  "client": "lab", "client_ref": "bookmark-1"
}'
```

返回的 `bookmark` 用于后续 `turn-loan-bookmark-page` 与 `read-loan-bookmark-page`。
