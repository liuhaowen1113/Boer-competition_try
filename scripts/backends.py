"""Backend ladder for PDF word extraction.

Every backend returns the same normalized shape so the layout layer never has to
know which library produced the boxes:

    Doc  = {"pages": [Page, ...], "backend": str, "meta": {...}}
    Page = {"index": 1, "width": float, "height": float, "words": [Word, ...],
            "lines": [Line, ...], "images": int}
    Word = {"t": str, "x0","y0","x1","y1": float, "size": float|None,
            "font": str|None, "bold": bool, "line": int}
    Line = {"text": str, "x0","y0","x1","y1": float, "size": float,
            "font": str|None, "bold": bool, "words": [int, ...]}

Coordinates are PDF points with the origin at the top-left of the page (the
convention PyMuPDF and pdfplumber use), page numbers are 1-based.

Backends are tried in this order, best evidence first:
    pymupdf        -> words + per-line font size, tables, rendering
    pdfplumber     -> words + size/fontname
    pdftotext      -> poppler -bbox-layout XML (word boxes, no font size)
    pypdf          -> text only, boxes are synthesised from line order
    pdfmini        -> stdlib-only parser bundled with this skill
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys

WORD_RE = re.compile(r"\S+")


def _mkword(t, x0, y0, x1, y1, size=None, font=None, bold=False, line=0):
    return {"t": t, "x0": float(x0), "y0": float(y0), "x1": float(x1), "y1": float(y1),
            "size": size, "font": font, "bold": bool(bold), "line": line}


def _lines_from_words(words, page_index):
    """Group words into lines by vertical overlap; keep a stable reading order."""
    lines = {}
    for w in words:
        cy = (w["y0"] + w["y1"]) / 2.0
        h = max(1.0, w["y1"] - w["y0"])
        key = None
        for k, entry in lines.items():
            # a tall word (a title) must not swallow the small lines around it:
            # compare against the smaller of the two heights.
            if abs(cy - entry[0]) <= 0.42 * min(h, entry[1]):
                key = k
                break
        if key is None:
            key = len(lines)
            lines[key] = [cy, h, []]
        lines[key][2].append(w)
        # keep a running centre weighted by word count
        n = len(lines[key][2])
        lines[key][0] = (lines[key][0] * (n - 1) + cy) / n

    out = []
    for k, (cy, h, ws) in lines.items():
        ws.sort(key=lambda w: w["x0"])
        segments = [ws]

        for ws2 in segments:
            text, prev_x1, prev_sp = "", None, False
            for w in ws2:
                if prev_x1 is None:
                    text = w["t"]
                else:
                    gap = w["x0"] - prev_x1
                    ref = max(w.get("size") or 0, h)
                    if prev_sp or (gap > (0.18 * ref if ref else 1.5)):
                        text += " " + w["t"]
                    else:
                        text += w["t"]
                prev_x1 = w["x1"]
                prev_sp = bool(w.get("_sp"))
            sizes = [w["size"] for w in ws2 if w.get("size")]
            out.append({
                "text": text,
                "x0": min(w["x0"] for w in ws2),
                "y0": min(w["y0"] for w in ws2),
                "x1": max(w["x1"] for w in ws2),
                "y1": max(w["y1"] for w in ws2),
                "size": max(sizes) if sizes else None,
                "font": next((w["font"] for w in ws2 if w.get("font")), None),
                "bold": any(w.get("bold") for w in ws2),
                "_cy": cy,
            })
    out.sort(key=lambda l: (round(l["_cy"], 1), l["x0"]))
    for i, l in enumerate(out):
        l.pop("_cy", None)
        l["index"] = i
    return out


# --------------------------------------------------------------------------- backends


def _try_pymupdf(path):
    try:
        import pymupdf  # noqa: F401
        fitz = pymupdf
    except Exception:
        try:
            import fitz
        except Exception:
            return None
    doc = fitz.open(path)
    pages = []
    for pi in range(doc.page_count):
        page = doc[pi]
        rect = page.rect
        words = []
        # rawdict carries per-character boxes plus the span's typography; grouping
        # characters into words by gap keeps boxes exact and keeps font size.
        try:
            raw = page.get_text("rawdict")
            for b in raw.get("blocks", []):
                for ln in b.get("lines", []):
                    for span in ln.get("spans", []):
                        size = span.get("size")
                        font = span.get("font")
                        bold = bool((span.get("flags") or 0) & 16)
                        buf, bx0, by0, bx1, by1 = [], 0, 0, 0, 0
                        chars = span.get("chars", [])
                        prev_x1 = None
                        for ch in chars:
                            c = ch.get("c", "")
                            bb = ch.get("bbox") or [0, 0, 0, 0]
                            if not c or c.isspace():
                                if buf:
                                    words.append(_mkword("".join(buf), bx0, by0, bx1, by1,
                                                         size, font, bold))
                                    words[-1]["_sp"] = True
                                    buf = []
                                prev_x1 = None
                                continue
                            gap = (bb[0] - prev_x1) if prev_x1 is not None else 0
                            if buf and size and gap > 0.16 * size:
                                words.append(_mkword("".join(buf), bx0, by0, bx1, by1,
                                                     size, font, bold))
                                buf = []
                            if not buf:
                                bx0, by0, bx1, by1 = bb[0], bb[1], bb[2], bb[3]
                            else:
                                bx0 = min(bx0, bb[0]); by0 = min(by0, bb[1])
                                bx1 = max(bx1, bb[2]); by1 = max(by1, bb[3])
                            buf.append(c)
                            prev_x1 = bb[2]
                        if buf:
                            words.append(_mkword("".join(buf), bx0, by0, bx1, by1,
                                                 size, font, bold))
        except Exception:
            words = []
        if not words:
            try:
                for r in page.get_text("words"):
                    x0, y0, x1, y1, t = r[0], r[1], r[2], r[3], r[4]
                    if t.strip():
                        words.append(_mkword(t, x0, y0, x1, y1))
            except Exception:
                pass
        pages.append({"index": pi + 1, "width": rect.width, "height": rect.height,
                      "words": words, "images": len(page.get_images(full=True))})
    doc.close()
    return {"pages": pages, "backend": "pymupdf", "meta": {}}


def _try_pdfplumber(path):
    try:
        import pdfplumber
    except Exception:
        return None
    pages = []
    with pdfplumber.open(path) as pdf:
        for pi, page in enumerate(pdf.pages):
            words = []
            try:
                raw = page.extract_words(extra_attrs=["size", "fontname"], keep_blank_chars=False)
            except Exception:
                raw = []
            for w in raw:
                t = w.get("text", "")
                if not t.strip():
                    continue
                words.append(_mkword(t, w["x0"], w["top"], w["x1"], w["bottom"],
                                     w.get("size"), w.get("fontname"),
                                     "bold" in (w.get("fontname") or "").lower()))
            pages.append({"index": pi + 1, "width": page.width, "height": page.height,
                          "words": words, "images": len(page.images)})
    return {"pages": pages, "backend": "pdfplumber", "meta": {}}


_PDTOTE = re.compile(r'<word xMin="([\d.\-]+)" yMin="([\d.\-]+)" xMax="([\d.\-]+)" yMax="([\d.\-]+)">(.*?)</word>', re.S)
_PAGE = re.compile(r'<page width="([\d.\-]+)" height="([\d.\-]+)">(.*?)</page>', re.S)


def _try_pdftotext(path):
    exe = shutil.which("pdftotext")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "-bbox-layout", "-enc", "UTF-8", path, "-"],
                             capture_output=True, timeout=180)
        xml = out.stdout.decode("utf-8", "replace")
    except Exception:
        return None
    if "<page" not in xml:
        return None
    pages = []
    for pi, m in enumerate(_PAGE.finditer(xml)):
        w, h, body = float(m.group(1)), float(m.group(2)), m.group(3)
        words = []
        for wm in _PDTOTE.finditer(body):
            x0, y0, x1, y1, t = (float(wm.group(1)), float(wm.group(2)),
                                 float(wm.group(3)), float(wm.group(4)), wm.group(5))
            t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                 .replace("&quot;", '"').replace("&#39;", "'"))
            if t.strip():
                words.append(_mkword(t, x0, y0, x1, y1))
        pages.append({"index": pi + 1, "width": w, "height": h, "words": words, "images": 0})
    return {"pages": pages, "backend": "pdftotext", "meta": {}}


def _try_pypdf(path):
    try:
        from pypdf import PdfReader
    except Exception:
        return None
    reader = PdfReader(path)
    pages = []
    for pi, page in enumerate(reader.pages):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        box = page.mediabox
        w, h = float(box.width), float(box.height)
        words, y = [], 40.0
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            x = 40.0
            for tok in WORD_RE.findall(line):
                width = max(4.0, 4.6 * len(tok))
                words.append(_mkword(tok, x, y, x + width, y + 10.0, 10.0, None, False))
                x += width + 4.0
            y += 12.0
        pages.append({"index": pi + 1, "width": w, "height": h, "words": words, "images": 0})
    return {"pages": pages, "backend": "pypdf", "meta": {"synthetic_boxes": True}}


def _try_pdfmini(path):
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    try:
        import pdfmini
    except Exception:
        return None
    return pdfmini.extract(path)


BACKENDS = [
    ("pymupdf", _try_pymupdf),
    ("pdfplumber", _try_pdfplumber),
    ("pdftotext", _try_pdftotext),
    ("pypdf", _try_pypdf),
    ("pdfmini", _try_pdfmini),
]


def available_backends():
    """Which backends can actually run here (probe only, no extraction)."""
    import importlib.util
    found = []
    checks = {
        "pymupdf": lambda: (importlib.util.find_spec("pymupdf") is not None
                            or importlib.util.find_spec("fitz") is not None),
        "pdfplumber": lambda: importlib.util.find_spec("pdfplumber") is not None,
        "pdftotext": lambda: shutil.which("pdftotext") is not None,
        "pypdf": lambda: importlib.util.find_spec("pypdf") is not None,
        "pdfmini": lambda: True,
    }
    for name, _fn in BACKENDS:
        try:
            ok = checks[name]()
        except Exception:
            ok = False
        if ok:
            found.append(name)
    return found


def extract(path, backend=None, allow_text_only=True):
    """Run the ladder (or one named backend) and return a normalized Doc."""
    order = BACKENDS if not backend else [b for b in BACKENDS if b[0] == backend]
    errors = []
    for name, fn in order:
        try:
            doc = fn(path)
        except Exception as exc:  # backend present but failed on this file
            errors.append("%s: %s" % (name, exc))
            continue
        if not doc or not doc.get("pages"):
            errors.append("%s: no pages" % name)
            continue
        total = sum(len(p["words"]) for p in doc["pages"])
        if total == 0 and allow_text_only:
            errors.append("%s: no words" % name)
            continue
        doc["meta"]["errors"] = errors
        for p in doc["pages"]:
            p["lines"] = _lines_from_words(p["words"], p["index"])
        doc["meta"]["words"] = total
        doc["meta"]["pages"] = len(doc["pages"])
        return doc
    raise RuntimeError("no backend produced text: " + "; ".join(errors))


if __name__ == "__main__":
    p = sys.argv[1]
    b = sys.argv[2] if len(sys.argv) > 2 else None
    d = extract(p, b)
    print(json.dumps({"backend": d["backend"], "pages": len(d["pages"]),
                      "words": d["meta"]["words"]}, ensure_ascii=False, indent=2))
