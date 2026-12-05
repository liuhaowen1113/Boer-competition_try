# result.json 字段契约（schema `pdfstruct/1.0`）

每一层都回答两个问题：**是什么**、**在哪**。没有 `page` + `bbox` 的结论，评测时无法核验，等同于没有。

## 顶层

| 字段 | 类型 | 说明 |
|---|---|---|
| `schema` | string | 固定 `pdfstruct/1.0` |
| `case_id` | string | 来自 `case.json` 的 `case_id`/`id`/`name`，缺失时用文件名 |
| `status` | `ok` / `partial` / `unreadable` | 见下方判定规则 |
| `input` | object | `file`、`pages`、`backend`、`text_layer`、`chars_total` |
| `document` | object | `title`、`authors`、`affiliations`、`abstract`（找不到就 `null`） |
| `sections` | array | 章节，见下 |
| `tables` | array | 表格网格 |
| `figures` | array | 图注（`caption`/`label`/`page`/`bbox`） |
| `table_captions` | array | 表注，结构同上 |
| `equations` | array | `text`/`number`/`page`/`bbox` |
| `references` | array | 参考文献条目 |
| `furniture` | array | 被剔除的页眉/页脚/页码，`kind` + `text` + `page` + `bbox` |
| `layout` | object | `body_font_size`、`columns_per_page`、`reading_order` 说明 |
| `coverage` | object | `chars_total`、`chars_in_blocks`、`ratio`、逐页明细 |
| `evidence` | object | `page_number_base`、`bbox_format`、`block_unit` |
| `contract` | object | 按 `case.json` 的 `output_contract` 填的字段 |
| `uncertainty` | array | `{kind, detail}`，每条对应一个"没做到/不确定" |
| `notes` | array | 解析过程中的说明（例如作者行未找到） |
| `change_records` | array | 本次运行做了什么（时间、动作、结果） |

## `sections[]`

```json
{
  "index": 0,
  "level": 1,
  "number": "1",
  "title": "Introduction",
  "page": 2,
  "bbox": [56.8, 57.1, 553.0, 70.4],
  "char_count": 812,
  "paragraphs": [
    {"text": "...", "page": 2, "bbox": [...], "lines": 4, "size": 10.0}
  ]
}
```

- `level` 由编号深度决定：`1` → 1，`1.2` → 2，`1.2.3` → 3；无编号的标题词（Abstract/References）为 1。
- `bbox` 覆盖标题行本身；段落各自带 bbox，可逐段回看。
- 段落文本由该栏内的行按阅读顺序合并，行尾连字符断词会被重新拼回。

## `tables[]`

```json
{
  "bbox": [56.8, 459.5, 400.2, 520.0],
  "rows": [["Parameter", "Value"], ["Column count", "2"]],
  "header": ["Parameter", "Value"],
  "n_rows": 2,
  "n_cols": 2,
  "page": 2,
  "detected_by": "heuristic-rows"
}
```

空单元格保留为 `""`（表示"这一格是空的"），**不用占位文字填充**。合并单元格不拆，保持原行内容在该列。

## `coverage`

`ratio = chars_in_blocks / chars_total`，两侧都忽略空白字符（块内用空格连接行，词流不用，直接比会虚高）。

判定：

- `ratio >= 0.85` 且 `chars_total > 0` → `status: ok`
- `0 < ratio < 0.85` → `status: partial`，并给出 `low_coverage`
- `chars_total == 0` → `status: unreadable`，并给出 `no_text_layer`

## `contract`

`case.json` 形如：

```json
{"case_id": "demo-1", "output_contract": {"title": "...", "sections": "...", "summary": "..."}}
```

结果里按键填充。**无法确定性得到的键一律 `null`**，并在 `uncertainty` 里加一条：

```json
{"field": "summary", "reason": "no deterministic extractor for this field; left null instead of guessing"}
```

## 兼容性

- 额外字段只会增加，不会删除；读取方应忽略未知键。
- `blocks.json` / `tables.json` 是中间产物，schema 分别为 `pdfstruct-blocks/1`、`pdfstruct-tables/1`。
