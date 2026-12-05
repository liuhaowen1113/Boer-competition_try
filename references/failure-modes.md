# 异常处置手册

原则：**能确定的说确定，不能确定的写进 `uncertainty`，绝不补写**。

## 扫描件 / 无文字层

`probe` 会给出 `text_layer: false`（或 `chars_total: 0`）。不要直接把结果当"空文档"交差。

```
1) 有 pdftoppm + tesseract：
   pdftoppm -r 300 -png paper.pdf page
   for f in page-*.png; do tesseract "$f" "${f%.png}" -l chi_sim+eng; done
   → 把每页 OCR 的文本按行重建为块，bbox 用 tesseract tsv 的行框
   → result.json.input.method = "ocr"
   → uncertainty += {kind: "ocr_precision", detail: "字符级精度不可保证"}

2) 没有 OCR 工具：
   status = "unreadable"
   给出确定事实：页数、页面尺寸、每页图像数
   uncertainty += {kind: "no_text_layer", detail: "需要 OCR 才能继续"}
```

## 加密 PDF

`pdfmini` 在解析前会检测 `/Encrypt` 并直接抛 `encrypted PDF`；其它后端会以各自的异常失败。所有后端都失败时：

```
status = "unreadable"
uncertainty += {kind: "encrypted", detail: "需要先解密或获得可读副本"}
```

不要尝试用空密码爆破或跳过加密——那是另一个工具的职责。

## 中文乱码 / 字体缺 ToUnicode

表现：`chars_total` 正常但文本是 `���` 或空字符串；`pages_without_text` 非空。

处理：
- 换后端重试（PyMuPDF > pdfplumber > poppler > pdfmini），不同后端对 CMAP 的容错不同；
- 记录 `input.backend` 与实际使用的后端；
- 若仍乱码，`status: partial` + `uncertainty: {kind: "glyph_mapping_missing"}`，并给出受影响页码。

## 部分页是扫描页（混合文档）

`pages_without_text` 列出页码。不要因为"大部分页有文字"就报 `ok`：

```
status = "partial"
uncertainty += {kind: "mixed_document", detail: "第 X、Y 页无文字层，未纳入结构"}
```

## 覆盖率低（< 85%）

可能原因：页眉页脚被误删、跨栏行被丢弃、表格被当正文、脚注字号过小被过滤。

处理：
1. 看 `coverage.pages[]`，定位是哪几页低；
2. 用 `blocks.json` 对比 `pages[].words` 的字符数，找出没进块的文本；
3. 在 `uncertainty` 里写明"低覆盖的页与可能原因"，`status: partial`。

## 一次也没识别到标题

常见于：letter 格式的短文、无编号章节、标题字号与正文相同。

处理：`sections: []` + `uncertainty: {kind: "no_headings"}`，并把 `blocks.json` 原样交出——结构判断失败不等于解析失败。

## 后端全部不可用

`backends.extract` 抛 `RuntimeError: no backend produced text`。此时：

- 确认 `pdfmini` 是否可导入（它是纯标准库，理论上永远可用）；
- 若 PDF 结构极其异常（损坏的 xref、对象流嵌套），`pdfmini` 可能只解析出 0 页 → `status: unreadable`，并在 `notes` 写清是哪一层失败。

## 禁止事项

- 不要为了让 `status` 变成 `ok` 而调低 `ratio` 阈值；
- 不要用模型补全 OCR 没识别出来的段落；
- 不要在 `contract` 里填"看起来合理"的摘要/翻译/答案；
- 不要把 `bbox` 写成 `[0,0,0,0]` 占位——没有坐标就写 `null` 并声明。
