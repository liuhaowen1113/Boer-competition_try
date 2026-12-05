# pdfstruct

把科研 PDF 解析成**可复核**的结构：正文、章节层级、表格网格、公式编号、图表题注、参考文献，
每一条结论都带页码与 bbox，能被第三方按图索骥地验证。

这是一个 **Skill**（`SKILL.md` + 脚本 + 参考文档），不是一个云端服务：
它不联网、不上传论文、不需要任何 API key，全部在本地完成。

## 为什么不是"再写一个 pdftotext"

| 常见失败 | pdfstruct 的处理 |
|---|---|
| 双栏被逐行拼接，句子跨栏 | 左边缘聚类找栏沟 → 跨栏行按词拆开 → 栏内排序 |
| 页眉/页脚混进正文 | 位置带 + 跨页重复判定，剔除的还留在 `furniture[]` 里可复核 |
| 标题被吞进第一段 | 短行 + 无句末标点 + 字号更大 → 在段前断开 |
| 表格被当正文 | 列起点跨行重复 ≥3 行 → 重建行列网格，空格留空 |
| 只给一段"看起来像全文"的文字 | 每个块都有 `page` + `bbox`；`evidence.md` 是可直接查证的索引 |
| 抽不出来就编 | 抽不出来 → `null` + `uncertainty` 条目，`status` 降为 `partial`/`unreadable` |

## 快速开始

```bash
python3 scripts/pdfstruct.py probe --pdf PAPER.pdf
python3 scripts/pdfstruct.py run   --pdf PAPER.pdf --case case.json --out out/ --preview
python3 scripts/pdfstruct.py selfcheck --result out/result.json
```

只需要 Python 3.8+，**零第三方依赖**。有 PyMuPDF / pdfplumber / poppler / pypdf 时自动优先使用，
没有时退化到内置的纯标准库解析器 `pdfmini`（支持对象流、Flate、ToUnicode CMap、CTM）。

## 目录

```
SKILL.md                     Agent 读取的入口：何时用、怎么跑、输出契约、失败处置
scripts/pdfstruct.py         CLI：probe / run / selfcheck
scripts/backends.py          后端阶梯，统一输出 words/lines/bbox/size
scripts/pdfmini.py           纯标准库 PDF 解析器（最后一道防线）
scripts/layout.py            分栏、阅读顺序、段落、章节、表格、公式、图注
scripts/emit.py              result.json 组装，contract 字段填充
references/output-contract.md  字段级契约
references/layout-rules.md     判定规则与阈值（可复核）
references/failure-modes.md    异常处置
examples/                    示意输入输出（非正式案例答案）
```

## 本机验证记录（真实执行，不是估计）

在开发机上跑了三份文档（**均为自制或公开的非评审材料**，仅用于验证流水线行为）：

| 文档 | 页数 | 结果 |
|---|---|---|
| 双栏合成论文（标题/作者/摘要/4 节/3 列表格/编号公式/图注/参考文献） | 2 | 章节 4、表格 1（4×2，与可提取单元格一致）、公式 1、图注 1、覆盖率 1.00 |
| 表格密集页（3 张 6×4 表） | 1 | 表格 3（均 4×4 重建，空单元格保留为空串）、覆盖率 1.00 |
| 中文培训手册（单栏，含标题层级与状态表） | 12 | 章节 31、表格 1（6×2，中文表头正确）、覆盖率 1.00 |

后端一致性：同一份中文 PDF 用 PyMuPDF 与纯标准库 `pdfmini` 分别解析，行结构、字符数（280/页）一致，
说明在没有第三方库的环境里不会退化成不可用。

**没有做的事**：没有跑平台正式案例，没有声称任何评测分数。此仓库不含正式案例答案、白板或测试成绩。

## 已知边界

- 不做公式符号级结构（上下标/分式），只做整行识别 + 编号抽取；
- 不做合并单元格还原；
- 不处理旋转页面（`/Rotate` 未应用）；
- 扫描件不进入主流水线：识别为 `unreadable` 并给出 OCR 分支说明；
- 三栏以上版面退化为单栏并在 `uncertainty` 声明。

## 许可

代码为本次参赛作品原创，随作品一起公开发布；示例文档为自制合成材料。
