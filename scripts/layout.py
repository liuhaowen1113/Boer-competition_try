"""Layout analysis: page furniture, columns, reading order, blocks, sections, tables.

Everything here works on the normalized `Doc` produced by backends.extract, so it
behaves the same whichever extractor produced the boxes.

The four questions the challenge names map onto this module:
    completeness -> furniture removal + block coverage accounting
    ordering     -> column bands + reading order
    structure    -> section hierarchy, table grid, formula/caption classification
    evidence     -> every block keeps page + bbox + character offsets
"""

from __future__ import annotations

import re

HEADING_NUM = re.compile(r"^\s*(\d+(?:\.\d+){0,3})\.?\s+(\S.{0,120})$")
_CN_HEADINGS = ("\u6458\u8981|\u5f15\u8a00|\u81f4\u8c22|\u53c2\u8003\u6587\u732e|\u7ed3\u8bba|"
                "\u8ba8\u8bba|\u65b9\u6cd5|\u7ed3\u679c|\u5b9e\u9a8c|\u76f8\u5173\u5de5\u4f5c|\u80cc\u666f")
HEADING_WORDS = re.compile(
    r"^\s*(abstract|" + _CN_HEADINGS + r"|introduction|related work|background|"
    r"methods?|methodology|approach|materials? and methods|results?|experiments?|"
    r"discussion|conclusions?|conclusion and outlook|references|bibliography|"
    r"acknowledg(?:e)?ments?|appendix|supplementary)\s*[:\uff1a]?\s*$", re.I)
CAPTION = re.compile(r"^\s*(fig(?:ure)?\.?|tab(?:le)?\.?|\u56fe|\u8868|scheme|algorithm)\s*"
                     r"([0-9]+[a-zA-Z]?|[IVX]+)\b", re.I)
EQ_NUM_RIGHT = re.compile(r"\(\s*(\d+(?:\.\d+)?[a-zA-Z]?)\s*\)\s*$")
REF_ITEM = re.compile(r"^\s*(\[\d+\]|\d+\.\s|\u2022)\s*\S")
MATH_CHARS = set("=+\u2212\u00d7\u00f7\u2211\u222b\u221a\u2264\u2265\u2260\u2248\u221d\u03b1\u03b2\u03b3\u03b4"
                 "\u03b5\u03b6\u03b7\u03b8\u03b9\u03ba\u03bb\u03bc\u03bd\u03be\u03c0\u03c1\u03c3\u03c4\u03c6"
                 "\u03c7\u03c8\u03c9\u0391\u0392\u0393\u0394\u03a3\u03a0\u03a9\u2192\u2190\u00b1\u2202\u2207\u2020\u2021*")


def _norm(text):
    """Normalise furniture text so page numbers and dates still compare equal."""
    t = re.sub(r"\d+", "#", text.strip().lower())
    t = re.sub(r"\s+", " ", t)
    return t[:80]


def detect_furniture(doc):
    """Header / footer / page-number lines. Returns {(page, line_index): kind}."""
    marks = {}
    heights = [p["height"] for p in doc["pages"]] or [792.0]
    n_pages = len(doc["pages"])
    seen_top, seen_bottom = {}, {}

    for page in doc["pages"]:
        h = page["height"] or heights[0]
        for ln in page["lines"]:
            rel = ln["y0"] / h if h else 0
            text = ln["text"].strip()
            if not text:
                continue
            if rel < 0.075:
                seen_top.setdefault(_norm(text), []).append((page["index"], ln["index"]))
            elif rel > 0.92:
                seen_bottom.setdefault(_norm(text), []).append((page["index"], ln["index"]))
            # standalone page numbers, anywhere in the outer 10% band
            if re.fullmatch(r"[-\u2013\u2014\s]*\d{1,4}[-\u2013\u2014\s]*", text) and (rel < 0.10 or rel > 0.90):
                marks[(page["index"], ln["index"])] = "page_number"

    for table, kind in ((seen_top, "header"), (seen_bottom, "footer")):
        for key, hits in table.items():
            pages = {p for p, _ in hits}
            if len(pages) >= max(3, min(n_pages, 3)) and len(pages) >= n_pages * 0.5:
                for p, i in hits:
                    marks.setdefault((p, i), kind)
    return marks


def detect_columns(lines, page_width, page=None):
    """Return column bands [(x0, x1)] covering the body of one page.

    Primary evidence is the gutter itself: on a multi-column page the same wide
    inter-word gap shows up at the same x on many baselines.  Full-width lines
    (title, abstract) do not vote, so they cannot hide the gutter.  A coverage
    histogram is the fallback when no word boxes are available.
    """
    if not lines:
        return [(0.0, page_width)]
    body = [l for l in lines if l.get("_body", True)] or lines
    max_x = max(l["x1"] for l in body)
    min_x = min(l["x0"] for l in body)

    if page is not None and page.get("words") and len(body) >= 6:
        # column geometry from where lines *start*: a body column produces a dense
        # cluster of identical left edges, and the gutter sits between clusters.
        starts = sorted(l["x0"] for l in body)
        clusters, cur = [], [starts[0]]
        for x in starts[1:]:
            if x - cur[-1] <= 25.0:
                cur.append(x)
            else:
                clusters.append(cur)
                cur = [x]
        clusters.append(cur)
        need = max(3, int(0.10 * len(body)))
        clusters = [c for c in clusters if len(c) >= need]
        if len(clusters) >= 2:
            edges = [min(l["x0"] for l in body)]
            ok = True
            for i in range(len(clusters) - 1):
                left = [l for l in body if clusters[i][0] - 1 <= l["x0"] <= clusters[i][-1] + 1]
                right_start = min(clusters[i + 1])
                xs = sorted(l["x1"] for l in left)
                if not xs:
                    ok = False
                    break
                g0 = xs[int(len(xs) * 0.75)]           # typical right edge, robust to glued lines
                g1 = right_start
                if not (8.0 <= g1 - g0 <= 130.0):
                    ok = False
                    break
                if g0 < 0.22 * page_width or g1 > 0.80 * page_width:
                    ok = False
                    break
                edges.extend([g0, g1])
            edges.append(max(l["x1"] for l in body))
            if ok and len(edges) >= 4:
                return [(edges[i], edges[i + 1]) for i in range(0, len(edges) - 1, 2)]

    narrow = [l for l in body if (l["x1"] - l["x0"]) < 0.62 * page_width]
    probe = narrow if len(narrow) >= 4 else body
    span = max(1.0, max_x - min_x)
    if span < 0.45 * page_width:
        return [(min_x, max_x)]

    # coverage of the horizontal axis by line boxes, in 2pt bins
    bins = int(page_width // 2) + 1
    cover = [0] * bins
    for l in probe:
        a = int(max(0, l["x0"]) // 2)
        b = int(min(page_width, l["x1"]) // 2)
        for i in range(a, min(b + 1, bins)):
            cover[i] += 1
    if not any(cover):
        return [(min_x, max_x)]

    # gutters: runs of empty bins inside the horizontal middle
    lo, hi = int(0.12 * page_width // 2), int(0.88 * page_width // 2)
    gutters, run = [], None
    for i in range(lo, hi + 1):
        if cover[i] == 0:
            run = i if run is None else run
        elif run is not None:
            if (i - run) * 2 >= 10:
                gutters.append((run * 2, i * 2))
            run = None
    if run is not None and (hi + 1 - run) * 2 >= 10:
        gutters.append((run * 2, (hi + 1) * 2))

    # a real gutter separates text on both sides across most of the page height
    def separates(g):
        left = sum(1 for l in body if l["x1"] <= g[0] + 2)
        right = sum(1 for l in body if l["x0"] >= g[1] - 2)
        return left >= 3 and right >= 3

    gutters = [g for g in gutters if separates(g)]
    if not gutters:
        return [(min_x, max_x)]
    # keep at most two gutters (three columns) and drop near-duplicates
    gutters.sort()
    keep = [gutters[0]]
    for g in gutters[1:]:
        if g[0] - keep[-1][1] > 20:
            keep.append(g)
    keep = keep[:2]

    edges = [min_x] + [x for g in keep for x in g] + [max_x]
    bands = []
    for i in range(0, len(edges) - 1, 2):
        bands.append((edges[i], edges[i + 1]))
    return bands


def _is_full_width(line, bands, page_width):
    if len(bands) <= 1:
        return True
    left, right = bands[0][0], bands[-1][1]
    if line["x1"] - line["x0"] > 0.82 * (right - left):
        return True
    # a line crossing a gutter belongs to the full-width flow
    for i in range(1, len(bands)):
        g0, g1 = bands[i - 1][1], bands[i][0]
        if line["x0"] < g0 and line["x1"] > g1:
            return True
    return False


def _split_line_into_bands(line, page, bands):
    """A baseline that runs across a gutter is really two column lines glued together."""
    if len(bands) <= 1:
        return [line]
    ws = [w for w in page["words"]
          if line["y0"] - 1.5 <= (w["y0"] + w["y1"]) / 2 <= line["y1"] + 1.5
          and line["x0"] - 2 <= w["x0"] and w["x1"] <= line["x1"] + 2]
    if not ws:
        return [line]

    def band_index(x):
        idx = 0
        for i, (b0, _b1) in enumerate(bands):
            if x >= b0 - 2:
                idx = i
        return idx

    buckets = {}
    for w in sorted(ws, key=lambda w: w["x0"]):
        buckets.setdefault(band_index((w["x0"] + w["x1"]) / 2), []).append(w)
    if len(buckets) <= 1:
        return [line]

    out = []
    for bi in sorted(buckets):
        part = buckets[bi]
        text, prev, prev_sp = "", None, False
        for w in part:
            if prev is None:
                text = w["t"]
            else:
                gap = w["x0"] - prev["x1"]
                ref = max(w.get("size") or 0, line.get("size") or 10)
                if prev_sp or gap > 0.18 * ref:
                    text += " " + w["t"]
                else:
                    text += w["t"]
            prev = w
            prev_sp = bool(w.get("_sp"))
        out.append({
            "text": text,
            "x0": min(w["x0"] for w in part), "y0": min(w["y0"] for w in part),
            "x1": max(w["x1"] for w in part), "y1": max(w["y1"] for w in part),
            "size": line.get("size"), "font": line.get("font"), "bold": line.get("bold"),
            "index": line["index"] + bi / 100.0,
        })
    return out


def order_page(page, furniture):
    """Reading order for one page: full-width separators split multi-column regions."""
    raw = [l for l in page["lines"] if (page["index"], l["index"]) not in furniture]
    for l in raw:
        l["_body"] = True
    if not raw:
        return [], []
    bands = detect_columns(raw, page["width"], page)
    lines = []
    for l in raw:
        lines.extend(_split_line_into_bands(l, page, bands))
    for l in lines:
        l["_body"] = True
    full = [l for l in lines if _is_full_width(l, bands, page["width"])]
    narrow = [l for l in lines if l not in full]
    full.sort(key=lambda l: (l["y0"], l["x0"]))
    ordered = []
    prev_y = -1e9

    def band_of(line):
        cx = (line["x0"] + line["x1"]) / 2.0
        idx = 0
        for i, (bx0, bx1) in enumerate(bands):
            if cx >= bx0 - 2:
                idx = i
        return idx

    for f in full + [None]:
        y_limit = (f["y0"] if f is not None else 1e9)
        region = [l for l in narrow if prev_y <= (l["y0"] + l["y1"]) / 2 < y_limit]
        # each line belongs to exactly one column band, so no line can be emitted twice
        buckets = [[] for _ in bands]
        for l in region:
            buckets[band_of(l)].append(l)
        for b in buckets:
            b.sort(key=lambda l: (l["y0"], l["x0"]))
            ordered.extend(b)
        if f is not None:
            ordered.append(f)
            prev_y = f["y0"]
            narrow = [l for l in narrow if (l["y0"] + l["y1"]) / 2 >= y_limit]
    for i, l in enumerate(ordered):
        l["order"] = i
    return ordered, bands


def group_blocks(lines, page):
    """Merge consecutive ordered lines into blocks (same column, tight vertical gap)."""
    blocks = []
    cur = None
    for l in lines:
        h = max(1.0, l["y1"] - l["y0"])
        if cur is None:
            cur = {"lines": [l], "x0": l["x0"], "y0": l["y0"], "x1": l["x1"], "y1": l["y1"],
                   "size": l.get("size") or 0, "page": page["index"]}
            continue
        last = cur["lines"][-1]
        gap = l["y0"] - last["y1"]
        same_size = abs((l.get("size") or 0) - (last.get("size") or 0)) <= max(0.6, 0.06 * (cur["size"] or 10))
        left_ok = abs(l["x0"] - cur["x0"]) <= max(6.0, 0.9 * (l.get("size") or 10))
        centred = abs(l["x0"] - cur["x0"]) > 8 and l["x1"] < page["width"] * 0.75
        # a short, unpunctuated line that is larger than the next one is a heading,
        # not the first line of the paragraph below it
        heading_break = (len(last["text"].strip()) < 70
                         and not last["text"].strip().endswith((".", "\u3002", ":", "\uff1a"))
                         and (l.get("size") or 0) < (last.get("size") or 0) - 0.5)
        if gap <= 0.85 * h and same_size and left_ok and not centred and not heading_break:
            cur["lines"].append(l)
            cur["x0"] = min(cur["x0"], l["x0"]); cur["x1"] = max(cur["x1"], l["x1"])
            cur["y1"] = max(cur["y1"], l["y1"])
        else:
            blocks.append(cur)
            cur = {"lines": [l], "x0": l["x0"], "y0": l["y0"], "x1": l["x1"], "y1": l["y1"],
                   "size": l.get("size") or 0, "page": page["index"]}
    if cur:
        blocks.append(cur)
    for b in blocks:
        b["text"] = _join_lines([l["text"] for l in b["lines"]])
        b["size"] = max((l.get("size") or 0) for l in b["lines"])
        b["bold"] = any(l.get("bold") for l in b["lines"])
        b["page"] = page["index"]
    return blocks


def _join_lines(parts):
    out = ""
    for p in parts:
        p = p.strip()
        if not p:
            continue
        if not out:
            out = p
        elif out.endswith("-") and len(out) > 2 and out[-2].isalpha() and p[:1].islower():
            out = out[:-1] + p          # re-join a hyphenated line break
        else:
            out += " " + p
    return out


def classify_block(block, body_size):
    text = block["text"].strip()
    if not text:
        return "empty"
    size = block["size"] or body_size
    short = len(text) <= 110
    if CAPTION.match(text):
        return "caption"
    if EQ_NUM_RIGHT.search(text) and (sum(ch in MATH_CHARS for ch in text) >= 3 or "=" in text):
        return "equation"
    if short and HEADING_WORDS.match(text):
        return "heading1"
    if short:
        m = HEADING_NUM.match(text)
        if m and size >= body_size * 0.98:
            level = m.group(1).count(".") + 1
            return "heading%d" % min(level, 4)
        if block.get("bold") and size >= body_size * 1.02 and len(text) <= 90:
            return "heading2" if size < body_size * 1.35 else "heading1"
        if size >= body_size * 1.25:
            return "heading1"
    if REF_ITEM.match(text) and size <= body_size * 1.02:
        return "reference"
    if size < body_size * 0.92:
        return "footnote"
    return "paragraph"


def build_sections(blocks):
    sections = []
    current = None
    for b in blocks:
        kind = b["kind"]
        if kind == "title":
            continue
        if kind.startswith("heading"):
            level = int(kind[-1])
            m = HEADING_NUM.match(b["text"].strip())
            number = m.group(1) if m else None
            title = (m.group(2) if m else b["text"]).strip()
            current = {"level": level, "number": number, "title": title,
                       "page": b["page"], "bbox": b["bbox"], "paragraphs": [],
                       "children": []}
            sections.append(current)
            b["section"] = len(sections) - 1
            continue
        if current is not None and kind == "paragraph":
            current["paragraphs"].append({
                "text": b["text"], "page": b["page"], "bbox": b["bbox"],
                "lines": len(b["lines"]), "size": round(b["size"], 1)})
            b["section"] = len(sections) - 1
        elif b["kind"] in ("reference", "caption", "equation", "footnote", "paragraph"):
            b["section"] = len(sections) - 1 if current is not None else None
    return sections


# --------------------------------------------------------------------------- tables


def _row_cells(line, words):
    """Cells on one text line: words separated by gaps wider than 1.6 space widths."""
    ws = sorted(words, key=lambda w: w["x0"])
    cells, cur = [], []
    prev = None
    for w in ws:
        if prev is not None:
            gap = w["x0"] - prev["x1"]
            ref = max(w.get("size") or prev.get("size") or 10, 1.0)
            if gap > 1.6 * ref:
                cells.append(cur)
                cur = []
        cur.append(w)
        prev = w
    if cur:
        cells.append(cur)
    return cells


def find_tables(page, lines, body_size):
    """Heuristic table detection: >=3 consecutive rows with >=2 aligned cells."""
    if page.get("tables"):
        return page["tables"]
    rows = []
    for l in lines:
        words = [w for w in page["words"]
                 if l["y0"] - 1 <= (w["y0"] + w["y1"]) / 2 <= l["y1"] + 1
                 and l["x0"] - 2 <= w["x0"] and w["x1"] <= l["x1"] + 2]
        cells = _row_cells(l, words)
        rows.append((l, cells))

    candidates = [i for i, (_, cells) in enumerate(rows) if len(cells) >= 2]
    tables = []
    i = 0
    while i < len(rows):
        if len(rows[i][1]) < 2:
            i += 1
            continue
        j = i
        while j + 1 < len(rows) and len(rows[j + 1][1]) >= 2:
            j += 1
        if j - i + 1 >= 3:
            block = rows[i:j + 1]
            # column starts must line up across the run
            starts = [[round(c[0]["x0"] / 4.0) for c in cells] for _, cells in block]
            common = set(starts[0])
            for s in starts[1:]:
                common &= set(s)
            if len(common) >= 2:
                tables.append(_build_table(page, block))
                i = j + 1
                continue
        i += 1
    for t in tables:
        t["page"] = page["index"]
        t["detected_by"] = "heuristic-rows"
    return tables


def _build_table(page, block):
    """Cluster cell x-starts into columns with an 8pt tolerance (not fixed rounding)."""
    starts = sorted({round(c[0]["x0"], 1) for _, cells in block for c in cells})
    centers = []
    for x in starts:
        if not centers or x - centers[-1] > 8.0:
            centers.append(x)
    grid = []
    for _, cells in block:
        row = [""] * len(centers)
        for c in cells:
            idx = min(range(len(centers)), key=lambda i: abs(centers[i] - c[0]["x0"]))
            row[idx] = (row[idx] + " " + " ".join(w["t"] for w in c)).strip()
        grid.append(row)
    header = grid[0] if grid else []
    return {
        "bbox": [min(c[0]["x0"] for _, cells in block for c in cells),
                 min(l["y0"] for l, _ in block),
                 max(c[-1]["x1"] for _, cells in block for c in cells),
                 max(l["y1"] for l, _ in block)],
        "rows": grid,
        "header": header,
        "n_rows": len(grid),
        "n_cols": len(centers),
        "page": page["index"],
    }


# --------------------------------------------------------------------------- api


def analyze(doc):
    """Run the whole layout pipeline over a Doc and return the structured document."""
    furniture = detect_furniture(doc)
    body_sizes = []
    for page in doc["pages"]:
        for l in page["lines"]:
            if (page["index"], l["index"]) not in furniture:
                body_sizes.append(l.get("size") or 0)
    body_sizes = [s for s in body_sizes if s > 0]
    body_size = sorted(body_sizes)[len(body_sizes) // 2] if body_sizes else 10.0

    all_blocks, all_lines, page_bands, tables = [], [], {}, []
    for page in doc["pages"]:
        ordered, bands = order_page(page, furniture)
        page_bands[page["index"]] = bands
        blocks = group_blocks(ordered, page)
        for b in blocks:
            b["bbox"] = [round(b["x0"], 2), round(b["y0"], 2), round(b["x1"], 2), round(b["y1"], 2)]
            b["kind"] = classify_block(b, body_size)
            b["columns"] = [[round(a, 1), round(c, 1)] for a, c in bands]
        all_blocks.extend(blocks)
        all_lines.extend([l for l in ordered])
        tables.extend(find_tables(page, ordered, body_size))

    blocks = all_blocks
    # the paper title: first page, near the top, clearly larger than body text
    first_page = [b for b in blocks if b["page"] == 1]
    if first_page:
        cand = max(first_page[:5], key=lambda b: (b["size"], -b["y0"]))
        if cand["size"] >= body_size * 1.35 and len(cand["text"]) < 260:
            cand["kind"] = "title"
    # global reading order index
    for i, b in enumerate(blocks):
        b["index"] = i
        b["order"] = i
    sections = build_sections(blocks)

    figures = [{"caption": b["text"], "label": _fig_label(b["text"]),
                "page": b["page"], "bbox": b["bbox"], "block": b["index"]}
               for b in blocks if b["kind"] == "caption" and re.match(r"^\s*(fig|\u56fe)", b["text"], re.I)]
    captions_tables = [{"caption": b["text"], "label": _fig_label(b["text"]),
                        "page": b["page"], "bbox": b["bbox"], "block": b["index"]}
                       for b in blocks if b["kind"] == "caption" and not re.match(r"^\s*(fig|\u56fe)", b["text"], re.I)]
    equations = [{"text": b["text"], "number": (EQ_NUM_RIGHT.search(b["text"]).group(1)
                                                if EQ_NUM_RIGHT.search(b["text"]) else None),
                  "page": b["page"], "bbox": b["bbox"], "block": b["index"]}
                 for b in blocks if b["kind"] == "equation"]
    references = [{"text": b["text"], "page": b["page"], "bbox": b["bbox"], "block": b["index"]}
                  for b in blocks if b["kind"] == "reference"]
    furniture_items = []
    for page in doc["pages"]:
        for l in page["lines"]:
            kind = furniture.get((page["index"], l["index"]))
            if kind:
                furniture_items.append({"kind": kind, "text": l["text"], "page": page["index"],
                                        "bbox": [round(l["x0"], 2), round(l["y0"], 2),
                                                 round(l["x1"], 2), round(l["y1"], 2)]})

    return {
        "body_size": round(body_size, 2),
        "blocks": blocks,
        "lines": all_lines,
        "sections": sections,
        "tables": tables,
        "figures": figures,
        "table_captions": captions_tables,
        "equations": equations,
        "references": references,
        "furniture": furniture_items,
        "columns": {str(k): [[round(a, 1), round(b, 1)] for a, b in v] for k, v in page_bands.items()},
    }


def _fig_label(text):
    m = CAPTION.match(text)
    if not m:
        return None
    return "%s %s" % (m.group(1).rstrip(".").capitalize(), m.group(2))


def coverage_report(doc, laid):
    """Honest accounting: how much of the text layer reached the structure.

    Whitespace is ignored on both sides: blocks join lines with a space, the word
    stream does not, and comparing raw lengths would overstate coverage.
    """
    def solid(text):
        return sum(1 for ch in text if not ch.isspace())

    total_chars = 0
    per_page = []
    for page in doc["pages"]:
        n = sum(solid(w["t"]) for w in page["words"])
        total_chars += n
        body = sum(solid(b["text"]) for b in laid["blocks"] if b["page"] == page["index"])
        per_page.append({"page": page["index"], "chars": n, "chars_in_blocks": body})
    in_blocks = sum(solid(b["text"]) for b in laid["blocks"])
    return {"chars_total": total_chars, "chars_in_blocks": in_blocks,
            "pages": per_page,
            "ratio": round(in_blocks / total_chars, 4) if total_chars else 0.0}
