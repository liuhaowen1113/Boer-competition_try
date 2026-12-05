---
name: pdfstruct
description: 把科研 PDF 解析成可复核的结构化结果（正文/章节/表格/公式/图表题注/参考文献），每个结论都带页码与 bbox 证据。用于文献文档解析、论文结构化阅读、多栏阅读顺序修正、表格还原、扫描件识别判断，以及需要"指回原文"的问答与提取任务。
---

# pdfstruct — 证据锚定的科研 PDF 结构解析

## 什么时候用

- 输入是一篇（或一批）学术 PDF，要求输出正文、章节层级、表格、公式、图表题注、参考文献等结构化结果；
- 要求"每个结论能指回原文页码/区块"，不接受一段"看起来像全文"的文本；
- 版面是双栏/多栏、含跨页表格、含扫描页，常规 `pdftotext` 顺序错乱或丢内容；
- 需要在给出答案前先判断"这份 PDF 到底有没有文字层、值不值得继续"。

不适用：纯图片理解、公式语义求解、跨文档知识图谱构建——本 Skill 只负责"忠实且可核验地还原文档结构"。

## 输入与输出

**输入**：一个 PDF 路径；可选一个 `case.json`（含 `case_id` 与 `output_contract`，即本次任务要求填写的字段）。

**输出**（写到 `--out` 目录）：

| 文件 | 内容 |
|---|---|
| `result.json` | 主结果：前置信息、章节树、表格、图注、公式、参考文献、页眉页脚、覆盖率、`contract` 字段、不确定项 |
| `blocks.json` | 全部文本块，按阅读顺序，每块带 `page` / `bbox` / `kind` |
| `tables.json` | 表格网格（行列 + 表头 + bbox） |
| `evidence.md` | 人读的证据地图：每个结论 → 页码 + bbox |
| `preview/page-*.png` | 真实渲染的页面预览（仅在检测到渲染器时生成，不伪造） |

所有坐标是 PDF 点（pt），原点在页面左上角；页码从 1 开始。

## 标准流程（5 步）

```bash
# 1) 先探测，别急着解析：有没有文字层？有没有可用的解析后端？
python3 scripts/pdfstruct.py probe --pdf PAPER.pdf

# 2) 跑完整流水线（有 case.json 就带上，contract 字段会被填好）
python3 scripts/pdfstruct.py run --pdf PAPER.pdf --case case.json --out /app/output --preview

# 3) 机械自检，确认证据字段齐全、覆盖率达标
python3 scripts/pdfstruct.py selfcheck --result /app/output/result.json

# 4) 人工/Agent 复核 evidence.md：抽查 3 个章节标题、1 张表格、1 个公式，
#    确认页码与 bbox 指向的位置确实对得上

# 5) 把 result.json 的 contract 字段与 uncertainty 一起交给上层任务
```

`probe` 输出里有三个关键判断：

- `text_layer: false` → 这是扫描件，**不要**让主流水线硬跑；走下面的 OCR 分支。
- `backends_available` 只有 `pdfmini` → 环境里没有 PyMuPDF/pdfplumber/poppler，解析退化为纯标准库实现，bbox 是近似值，需在 `uncertainty` 里说明。
- `pages_without_text` 非空 → 混合文档（部分页是扫描页），逐页说明。

## 后端阶梯（同一个接口，自动降级）

| 顺序 | 后端 | 提供什么 | 缺失时的后果 |
|---|---|---|---|
| 1 | PyMuPDF (`pymupdf`/`fitz`) | 精确字符 bbox、字号、字体、渲染 | 退到下一档 |
| 2 | pdfplumber | 词级 bbox、字号、字体名 | 退到下一档 |
| 3 | poppler `pdftotext -bbox-layout` | 词级 bbox（无字号） | 退到下一档 |
| 4 | pypdf | 仅文本，盒子是按行合成的 | 版面判断变弱 |
| 5 | `pdfmini`（本 Skill 内置，纯标准库） | 文本 + 近似 bbox（含 ToUnicode/CMap、CTM 变换） | 永远可用 |

降级是**自动**的；`result.json.input.backend` 记录实际用的是哪一档，`backends.py` 里的失败原因写进 `meta.errors`，不隐藏。

## 版面判定的规则（可复核、可调）

- **页眉/页脚**：位于页面上下 7.5%/8% 带内，且同一文本在 ≥50% 页面的相同位置重复出现 → 判为 furniture，从正文流中剔除；单独的数字页码同样剔除。
- **分栏**：统计正文行的左边缘位置聚类（容差 25pt），相邻两簇之间若存在 8–130pt 的空隙、且落在页面中部 → 判定为栏间沟；最多支持三栏。行框覆盖率直方图作为无词框时的兜底。
- **跨栏行拆分**：同一基线上横跨栏沟的行，按词分到各自栏，避免"左栏句子接右栏句子"。
- **阅读顺序**：整页先被"通栏行"切成若干区域；区域内按栏从左到右、栏内从上到下；通栏行按 y 插入。
- **块合并**：同一栏、字号差 ≤0.6pt、行距 ≤0.85 行高、左边缘对齐 → 合并成段；短且无句末标点、字号更大的行会在段前断开（标题不被吞进段落）。
- **章节层级**：`1`/`1.1`/`1.1.1` 编号 + 字号/加粗 + 常见标题词（Abstract/Introduction/方法/结果/参考文献…）联合判定，层级取编号深度。
- **表格**：同一列起点在多行重复出现、连续 ≥3 行且 ≥2 个单元格 → 判定为表格；列中心用 8pt 容差聚类，空单元格保留为空串。
- **公式**：行内有 ≥3 个数学符号或等号，且行尾有 `(N)` 编号 → 归为公式，并抽出编号。
- **图注/表注**：`Figure|Fig.|Table|图|表 + 编号` 开头的短行。

阈值都写在代码里（`layout.py` 顶部常量或对应函数），改动会影响全部案例；不要为单个案例硬编码特例。

## 契约字段（`contract`）怎么填

`case.json` 里的 `output_contract` 决定 `result.json.contract` 的键。映射规则：

- 能确定性抽取的键（title/authors/abstract/sections/tables/figures/equations/references/page_count/full_text…）直接填；
- **无法确定性抽取的键（summary/translation/answers/keywords…）一律填 `null`**，并在 `uncertainty` 里写明原因。

这条是硬要求：**宁可留空并声明，也不要生成看似合理的假值**。评测方会区分"论文里没有"与"解析器没做"。

## 扫描件 / 无文字层怎么办

1. `probe` 报 `text_layer: false`；
2. 如果有 `pdftoppm` + `tesseract`：先渲染 300dpi，再逐页 OCR，OCR 文本按"行"回填为块，`result.json.input.method` 记 `ocr`，每块的 `bbox` 用 OCR 行框，`uncertainty` 里声明"字符级精度不可保证，可能有个位数识别错误"；
3. 没有 OCR 工具：`status` 置 `unreadable`，输出页数、页面尺寸、图像数量等**确定的事实**，并明确指出需要 OCR 才能继续。

不要用模型"看着像"补全扫描件内容——那是编造。

## 失败与异常（必须显式声明，不得静默）

| 现象 | 判定 | 处理 |
|---|---|---|
| 加密 PDF | `pdfmini` 直接抛 `encrypted PDF`；其它后端会报错 | `status: unreadable`，`uncertainty` 指明需要解密 |
| 全部后端都抽不出字 | 文本层为空 | `status: unreadable`，附页数与图像数 |
| 覆盖率 < 85% | 有内容没进块 | `status: partial`，列出未覆盖页 |
| 没有识别到任何章节标题 | 结构缺失 | `sections: []`，并在 `uncertainty` 写 `no_headings` |
| 字体无 ToUnicode（中文乱码） | 字符映射缺失 | 该页文本可能为空或乱码，`backend` 与 `pages_without_text` 会暴露 |

`selfcheck` 的硬检查（schema/case_id/status/证据字段/每条记录带 page+bbox）失败时退出码为 1；软检查（覆盖率、空 contract 字段）只告警。

## 最小示例

`examples/sample-case.json` + `examples/sample-result.json` 是一组**示意**输入输出（不是任何正式案例的答案），说明：

- 输入只给 PDF 路径与 `output_contract`；
- 输出里每个章节/表格/公式都带 `page` 与 `bbox`，`contract` 里能抽的字段有值、不能抽的为 `null`，`uncertainty` 逐条列明。

字段含义详见 `references/output-contract.md`；判定细则见 `references/layout-rules.md`；异常处置见 `references/failure-modes.md`。

## 自查清单（提交或交给上层前逐条过）

- [ ] `probe` 的 `text_layer` 与最终 `status` 一致（扫描件不应报 `ok`）
- [ ] `coverage.ratio` ≥ 0.85，否则 `status` 必须是 `partial`
- [ ] 随机抽 3 条 `sections`，按 `page` + `bbox` 回看原文，位置对得上
- [ ] 随机抽 1 张表，行列数与原文一致，空单元格没有被编造内容
- [ ] `contract` 里每一个 `null` 都在 `uncertainty` 里有对应说明
- [ ] `evidence.md` 能独立支撑结论（不看代码也能复核）
