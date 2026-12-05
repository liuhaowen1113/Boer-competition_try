"""Minimal, dependency-free PDF text extractor (stdlib only).

This is the last rung of the backend ladder: it exists so the skill still produces
evidence on a machine with no PyMuPDF, no pdfplumber, no poppler and no pypdf.
It parses the file structure directly (objects, object streams, page tree,
content streams, ToUnicode CMaps) and returns the same normalized shape as the
other backends.

Deliberate limits, stated honestly:
  * glyph widths are approximated (0.5 em for latin, 1.0 em for CJK) unless the
    font exposes /Widths, so bounding boxes are close but not exact;
  * form XObjects are not descended into (text inside them is skipped);
  * only Flate, ASCIIHex and ASCII85 filters are decoded;
  * encrypted PDFs are refused with a clear error instead of returning noise.
"""

from __future__ import annotations

import base64
import os
import re
import sys
import zlib

WS = b"\x00\t\n\x0c\r "
DELIM = b"()<>[]{}/%"


class PDFError(Exception):
    pass


# --------------------------------------------------------------------------- lexer


class Lexer:
    def __init__(self, data, pos=0):
        self.d = data
        self.i = pos

    def skip_ws(self):
        d, n = self.d, len(self.d)
        while self.i < n:
            c = d[self.i:self.i + 1]
            if c in WS:
                self.i += 1
            elif c == b"%":
                while self.i < n and d[self.i:self.i + 1] not in b"\r\n":
                    self.i += 1
            else:
                break

    def token(self):
        self.skip_ws()
        d, n = self.d, len(self.d)
        if self.i >= n:
            return None
        c = d[self.i:self.i + 1]
        if c == b"/":
            j = self.i + 1
            while j < n and d[j:j + 1] not in WS and d[j:j + 1] not in DELIM:
                j += 1
            tok = d[self.i:j]
            self.i = j
            return ("name", tok[1:])
        if c == b"(":
            return ("string", self._literal())
        if c == b"<":
            if d[self.i:self.i + 2] == b"<<":
                self.i += 2
                return ("dict_open", None)
            return ("string", self._hex())
        if c == b">":
            if d[self.i:self.i + 2] == b">>":
                self.i += 2
                return ("dict_close", None)
            self.i += 1
            return ("op", b">")
        if c == b"[":
            self.i += 1
            return ("array_open", None)
        if c == b"]":
            self.i += 1
            return ("array_close", None)
        j = self.i
        while j < n and d[j:j + 1] not in WS and d[j:j + 1] not in DELIM:
            j += 1
        raw = d[self.i:j]
        self.i = j
        if not raw:
            self.i += 1
            return ("op", c)
        try:
            if b"." in raw:
                return ("num", float(raw))
            return ("num", int(raw))
        except ValueError:
            return ("op", raw)

    def _literal(self):
        d, n = self.d, len(self.d)
        self.i += 1
        depth, out = 1, bytearray()
        while self.i < n:
            c = d[self.i:self.i + 1]
            if c == b"\\":
                nxt = d[self.i + 1:self.i + 2]
                mapping = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b",
                           b"f": b"\f", b"(": b"(", b")": b")", b"\\": b"\\"}
                if nxt in mapping:
                    out += mapping[nxt]
                    self.i += 2
                elif nxt.isdigit():
                    oct_digits = b""
                    self.i += 1
                    while len(oct_digits) < 3 and d[self.i:self.i + 1].isdigit():
                        oct_digits += d[self.i:self.i + 1]
                        self.i += 1
                    out.append(int(oct_digits, 8) & 0xFF)
                else:
                    self.i += 1
                continue
            if c == b"(":
                depth += 1
            elif c == b")":
                depth -= 1
                if depth == 0:
                    self.i += 1
                    break
            out += c
            self.i += 1
        return bytes(out)

    def _hex(self):
        d = self.d
        end = d.find(b">", self.i)
        if end < 0:
            end = len(d)
        hexs = re.sub(rb"[^0-9A-Fa-f]", b"", d[self.i + 1:end])
        if len(hexs) % 2:
            hexs += b"0"
        self.i = end + 1
        try:
            return bytes.fromhex(hexs.decode("ascii"))
        except ValueError:
            return b""


def parse_object(lex):
    """Parse one PDF object from the lexer (dict / array / number / name / string)."""
    tok = lex.token()
    return _parse_tok(lex, tok)


def _parse_tok(lex, tok):
    if tok is None:
        return None
    kind, val = tok
    if kind == "dict_open":
        d = {}
        while True:
            k = lex.token()
            if k is None or k[0] == "dict_close":
                break
            if k[0] != "name":
                continue
            d[k[1].decode("latin-1")] = _parse_value(lex)
        return d
    if kind == "array_open":
        arr = []
        while True:
            save = lex.i
            t = lex.token()
            if t is None:
                break
            if t[0] == "array_close":
                break
            lex.i = save
            arr.append(_parse_value(lex))
        return arr
    if kind == "name":
        return ("name", val.decode("latin-1"))
    if kind == "num":
        return val
    if kind == "string":
        return val
    return ("op", val)


def _parse_value(lex):
    """Parse a value that may be a reference `N G R`."""
    tok = lex.token()
    if tok is None:
        return None
    if tok[0] == "num" and isinstance(tok[1], int):
        save = lex.i
        t2 = lex.token()
        if t2 and t2[0] == "num" and isinstance(t2[1], int):
            t3 = lex.token()
            if t3 and t3[0] == "op" and t3[1] == b"R":
                return ("ref", tok[1], t2[1])
        lex.i = save
        return tok[1]
    return _parse_tok(lex, tok)


# --------------------------------------------------------------------------- document


DIRECT_OBJ = re.compile(rb"(?<![0-9])(\d+)\s+(\d+)\s+obj\b")


class Document:
    def __init__(self, data):
        self.data = data
        self.objs = {}
        if b"/Encrypt" in data[:200000]:
            raise PDFError("encrypted PDF (only unencrypted text extraction is supported)")
        self._scan_direct()
        self._expand_object_streams()

    # -- object table -------------------------------------------------------
    def _scan_direct(self):
        for m in DIRECT_OBJ.finditer(self.data):
            num = int(m.group(1))
            start = m.end()
            end = self.data.find(b"endobj", start)
            if end < 0:
                continue
            body = self.data[start:end]
            sidx = body.find(b"stream")
            if sidx >= 0 and (sidx == 0 or body[sidx - 1:sidx] in b"\r\n\t "):
                head = body[:sidx]
                sstart = sidx + 6
                if body[sstart:sstart + 2] == b"\r\n":
                    sstart += 2
                elif body[sstart:sstart + 1] in b"\r\n":
                    sstart += 1
                raw = body[sstart:]
                # strip the trailing EOL before `endstream`
                raw = re.sub(rb"\r?\n?$", b"", raw)
                self.objs[num] = {"dict": self._parse_dict(head), "stream": raw}
            else:
                self.objs[num] = {"dict": self._parse_dict(body), "stream": None}

    def _parse_dict(self, body):
        try:
            lex = Lexer(body)
            val = parse_object(lex)
            return val if isinstance(val, dict) else {}
        except Exception:
            return {}

    def _expand_object_streams(self):
        for num, obj in list(self.objs.items()):
            d = obj["dict"]
            if d.get("Type") == ("name", "ObjStm") or d.get("Type") == "ObjStm":
                try:
                    data = self.stream_data(obj)
                except Exception:
                    continue
                if not data:
                    continue
                n = self.get(d.get("N")) or 0
                first = self.get(d.get("First")) or 0
                lex = Lexer(data)
                pairs = []
                for _ in range(int(n)):
                    a = lex.token()
                    b = lex.token()
                    if not a or not b:
                        break
                    pairs.append((int(a[1]), int(b[1])))
                for onum, off in pairs:
                    try:
                        sub = Lexer(data, int(first) + int(off))
                        self.objs.setdefault(int(onum), {"dict": parse_object(sub), "stream": None})
                    except Exception:
                        continue

    # -- access -------------------------------------------------------------
    def get(self, obj, depth=0):
        while isinstance(obj, tuple) and obj and obj[0] == "ref" and depth < 32:
            target = self.objs.get(obj[1])
            if target is None:
                return None
            obj = target["dict"]
            depth += 1
        if isinstance(obj, dict) and "stream" in obj:
            return obj["dict"]
        if isinstance(obj, dict) and set(obj.keys()) == {"dict", "stream"}:
            return obj["dict"]
        return obj

    def stream_data(self, obj):
        if isinstance(obj, tuple) and obj[0] == "ref":
            target = self.objs.get(obj[1], {})
        else:
            target = obj
        if not isinstance(target, dict) or target.get("stream") is None:
            return b""
        d = target["dict"]
        raw = target["stream"]
        filters = self.get(d.get("Filter"))
        if filters is None:
            filters = []
        elif isinstance(filters, str):
            filters = [filters]
        elif isinstance(filters, tuple):
            filters = [filters[1]]
        data = raw
        for f in filters:
            name = f[1] if isinstance(f, tuple) else f
            if name in ("FlateDecode", "Fl"):
                try:
                    data = zlib.decompress(data)
                except Exception:
                    try:
                        data = zlib.decompressobj().decompress(data)
                    except Exception:
                        return b""
            elif name in ("ASCIIHexDecode", "AHx"):
                hexs = re.sub(rb"[^0-9A-Fa-f]", b"", data)
                if len(hexs) % 2:
                    hexs += b"0"
                data = bytes.fromhex(hexs.decode("ascii"))
            elif name in ("ASCII85Decode", "A85"):
                try:
                    data = base64.a85decode(data, adobe=True)
                except Exception:
                    return b""
            else:
                return b""
        return data

    # -- pages --------------------------------------------------------------
    def pages(self):
        catalog = None
        for num, obj in self.objs.items():
            t = obj["dict"].get("Type")
            if t in (("name", "Catalog"), "Catalog"):
                catalog = obj["dict"]
                break
        if catalog is None:
            raise PDFError("no /Catalog found")
        root = self.get(catalog.get("Pages"))
        out = []

        def walk(node, inherited, depth=0):
            if not isinstance(node, dict) or depth > 64:
                return
            t = node.get("Type")
            tname = t[1] if isinstance(t, tuple) else t
            inh = dict(inherited)
            for key in ("MediaBox", "Resources", "Rotate"):
                if key in node:
                    inh[key] = node[key]
            if tname == "Pages" or ("Kids" in node):
                kids = self.get(node.get("Kids")) or []
                for k in kids:
                    walk(self.get(k), inh, depth + 1)
            else:
                out.append((node, inh))

        walk(root, {})
        return out

    def page_content(self, page, inherited):
        contents = page.get("Contents")
        if contents is None:
            return b""
        if isinstance(contents, list):
            chunks = []
            for c in contents:
                chunks.append(self.stream_data(c))
            return b"\n".join(chunks)
        # a reference to one stream, or an inline stream object
        return self.stream_data(contents)

    def page_resources(self, page, inherited):
        res = self.get(page.get("Resources")) or self.get(inherited.get("Resources")) or {}
        return res if isinstance(res, dict) else {}

    def page_box(self, page, inherited):
        box = self.get(page.get("MediaBox")) or self.get(inherited.get("MediaBox"))
        box = self.get(box)
        try:
            x0, y0, x1, y1 = [float(v) for v in box]
            return abs(x1 - x0), abs(y1 - y0), min(x0, x1), min(y0, y1)
        except Exception:
            return 612.0, 792.0, 0.0, 0.0


# --------------------------------------------------------------------------- fonts


def _cmap_from_tounicode(data):
    """Parse bfchar/bfrange sections without letting array members be read as ranges."""
    mapping = {}
    if not data:
        return mapping
    text = data.decode("latin-1", "replace")
    for m in re.finditer(r"beginbfchar(.*?)endbfchar", text, re.S):
        for src, dst in re.findall(r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", m.group(1)):
            try:
                mapping[int(src, 16)] = _utf16_to_str(dst)
            except Exception:
                continue
    entry = re.compile(
        r"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(?:<([0-9A-Fa-f]*)>|\[(.*?)\])", re.S)
    for m in re.finditer(r"beginbfrange(.*?)endbfrange", text, re.S):
        for em in entry.finditer(m.group(1)):
            try:
                lo, hi = int(em.group(1), 16), int(em.group(2), 16)
            except Exception:
                continue
            if hi < lo or hi - lo > 65536:
                continue
            dst = em.group(3)
            arr = em.group(4)
            if dst is not None:
                base = dst
                if len(base) == 4:
                    code = int(base, 16)
                    for k in range(hi - lo + 1):
                        mapping.setdefault(lo + k, chr(code + k))
                else:
                    s = _utf16_to_str(base)
                    for k in range(hi - lo + 1):
                        mapping.setdefault(lo + k, s)
            elif arr is not None:
                items = re.findall(r"<([0-9A-Fa-f]*)>", arr)
                for k, item in enumerate(items):
                    mapping.setdefault(lo + k, _utf16_to_str(item))
    return mapping


def _utf16_to_str(hexstr):
    if not hexstr:
        return ""
    if len(hexstr) % 4 == 0:
        try:
            raw = bytes.fromhex(hexstr)
            return raw.decode("utf-16-be", "replace")
        except Exception:
            pass
    try:
        return bytes.fromhex(hexstr).decode("latin-1")
    except Exception:
        return ""


class Font:
    def __init__(self, doc, fdict):
        fdict = doc.get(fdict) or {}
        self.subtype = _name(fdict.get("Subtype"))
        self.base = _name(fdict.get("BaseFont")) or ""
        self.two_byte = self.subtype == "Type0"
        self.enc = _name(fdict.get("Encoding")) or ""
        self.map = {}
        tu = fdict.get("ToUnicode")
        if tu is not None:
            try:
                self.map = _cmap_from_tounicode(doc.stream_data(tu))
            except Exception:
                self.map = {}
        self.widths = {}
        if not self.two_byte:
            w = doc.get(fdict.get("Widths"))
            first = doc.get(fdict.get("FirstChar")) or 0
            if isinstance(w, list):
                for k, val in enumerate(w):
                    try:
                        self.widths[int(first) + k] = float(doc.get(val) if isinstance(val, tuple) else val) / 1000.0
                    except Exception:
                        pass

    def decode(self, raw):
        out = []
        if self.two_byte:
            for i in range(0, len(raw) - 1, 2):
                code = (raw[i] << 8) | raw[i + 1]
                out.append((self.map.get(code) or "", 1.0))
        else:
            for b in raw:
                ch = self.map.get(b)
                if ch is None:
                    ch = bytes([b]).decode("cp1252", "replace")
                w = self.widths.get(b, 1.0 if ord(ch[0]) > 0x2E7F else 0.5) if ch else 0.5
                out.append((ch, w))
        return out


def _name(v):
    if isinstance(v, tuple):
        return v[1]
    return v if isinstance(v, str) else None


# --------------------------------------------------------------------------- content


TOKEN_RE = re.compile(rb"""
    (?P<ws>[\x00\t\n\x0c\r ]+)
  | (?P<comment>%[^\r\n]*)
  | (?P<str>\((?:[^()\\]|\\.|\([^()]*\))*\))
  | (?P<hex><[0-9A-Fa-f\x00\t\n\x0c\r ]*>)
  | (?P<arr_open>\[)
  | (?P<arr_close>\])
  | (?P<dict_open><<)
  | (?P<dict_close>>>)
  | (?P<name>/[^\s()<>\[\]{}/%]*)
  | (?P<num>[-+]?(?:\d+\.\d*|\.\d+|\d+))
  | (?P<op>[A-Za-z'"*]+)
""", re.X | re.S)


def _unescape(s):
    out = bytearray()
    i = 0
    while i < len(s):
        c = s[i:i + 1]
        if c == b"\\" and i + 1 < len(s):
            n = s[i + 1:i + 2]
            mp = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"b": b"\b", b"f": b"\f",
                  b"(": b"(", b")": b")", b"\\": b"\\"}
            if n in mp:
                out += mp[n]; i += 2; continue
            if n.isdigit():
                j, oct_d = i + 1, b""
                while j < len(s) and len(oct_d) < 3 and s[j:j + 1].isdigit():
                    oct_d += s[j:j + 1]; j += 1
                out.append(int(oct_d, 8) & 0xFF); i = j; continue
            i += 2; continue
        out += c; i += 1
    return bytes(out)


def _hexstr(s):
    h = re.sub(rb"[^0-9A-Fa-f]", b"", s)
    if len(h) % 2:
        h += b"0"
    try:
        return bytes.fromhex(h.decode("ascii"))
    except Exception:
        return b""


def extract_content(content, fonts, page_width, page_height, y_origin_top=True):
    """Return word dicts with approximate boxes from a content stream.

    Operands are buffered until their operator arrives: a string operand that feeds
    BDC/ActualText (which LibreOffice writes around every language run) is therefore
    not mistaken for displayed text.
    """
    words = []
    stack = []
    tm = [1, 0, 0, 1, 0, 0]
    ctm = [1, 0, 0, 1, 0, 0]
    ctm_stack = []
    font = None
    size = 10.0
    leading = 14.0
    cur = None  # [text, x0, y0, x1, y1, height]

    def flush():
        nonlocal cur
        if cur and cur[0].strip():
            words.append(cur)
        cur = None

    def add_text(txt, wunits):
        nonlocal cur
        if not txt:
            return
        # text space -> device space through the current transformation matrix
        sx = (abs(tm[0] ** 2 + tm[1] ** 2) ** 0.5) * (abs(ctm[0] ** 2 + ctm[1] ** 2) ** 0.5)
        sy = (abs(tm[2] ** 2 + tm[3] ** 2) ** 0.5) * (abs(ctm[2] ** 2 + ctm[3] ** 2) ** 0.5)
        sx = sx or 1.0
        sy = sy or 1.0
        tx, ty = tm[4], tm[5]
        h = abs(size * sy)
        w_dev = sum(wunits) * abs(size) * sx
        dev_x = ctm[0] * tx + ctm[2] * ty + ctm[4]
        dev_y = ctm[1] * tx + ctm[3] * ty + ctm[5]
        y_top = (page_height - dev_y - h) if y_origin_top else dev_y
        if cur is None:
            cur = [txt, dev_x, y_top, dev_x + max(w_dev, 1.0), y_top + h, h]
        else:
            cur[0] += txt
            cur[1] = min(cur[1], dev_x)
            cur[2] = min(cur[2], y_top)
            cur[3] = max(cur[3], dev_x + max(w_dev, 1.0))
            cur[4] = max(cur[4], y_top + h)
            cur[5] = max(cur[5], h)
        tm[4] = tx + sum(wunits) * abs(size)

    def show(raw):
        if not raw:
            return
        if font is None:
            txt = raw.decode("cp1252", "replace")
            add_text(txt, [0.5] * len(txt))
        else:
            glyphs = font.decode(raw)
            add_text("".join(g[0] for g in glyphs), [g[1] for g in glyphs])

    def push(value):
        if stack and isinstance(stack[-1], tuple) and stack[-1][0] == "arr":
            stack[-1][1].append(value)
        else:
            stack.append(value)

    for m in TOKEN_RE.finditer(content):
        kind = m.lastgroup
        raw = m.group()
        if kind in ("ws", "comment"):
            continue
        if kind == "num":
            try:
                push(float(raw))
            except ValueError:
                pass
            continue
        if kind == "name":
            push(("name", raw[1:].decode("latin-1")))
            continue
        if kind == "str":
            push(("str", _unescape(raw[1:-1])))
            continue
        if kind == "hex":
            push(("str", _hexstr(raw)))
            continue
        if kind == "arr_open":
            stack.append(("arr", []))
            continue
        if kind == "arr_close":
            if stack and isinstance(stack[-1], tuple) and stack[-1][0] == "arr":
                items = stack.pop()[1]
                push(("tj", items))
            continue
        if kind != "op":
            continue

        op = raw.decode("latin-1")
        nums = [x for x in stack if isinstance(x, float)]
        if op == "BT":
            tm = [1, 0, 0, 1, 0, 0]
            flush()
            stack = []
        elif op == "ET":
            flush()
            stack = []
        elif op == "Tf":
            if len(stack) >= 2 and isinstance(stack[-1], float):
                size = stack[-1]
                name = stack[-2][1] if (isinstance(stack[-2], tuple) and stack[-2][0] == "name") else None
                font = fonts.get(name)
            stack = []
        elif op in ("Td", "TD"):
            if len(nums) >= 2:
                tm = [tm[0], tm[1], tm[2], tm[3], tm[4] + nums[-2], tm[5] + nums[-1]]
            flush()
            stack = []
        elif op == "Tm":
            if len(nums) >= 6:
                tm = [float(v) for v in nums[-6:]]
            flush()
            stack = []
        elif op == "T*":
            tm = [tm[0], tm[1], tm[2], tm[3], tm[4], tm[5] - leading]
            flush()
            stack = []
        elif op == "TL":
            if nums:
                leading = nums[-1]
            stack = []
        elif op == "Tj":
            if stack and isinstance(stack[-1], tuple) and stack[-1][0] == "str":
                show(stack[-1][1])
            stack = []
        elif op == "TJ":
            if stack and isinstance(stack[-1], tuple) and stack[-1][0] == "tj":
                for it in stack[-1][1]:
                    if isinstance(it, tuple) and it[0] == "str":
                        show(it[1])
                    elif isinstance(it, float):
                        tm[4] -= it / 1000.0 * abs(size)
            stack = []
        elif op == "'":
            tm = [tm[0], tm[1], tm[2], tm[3], tm[4], tm[5] - leading]
            if stack and isinstance(stack[-1], tuple) and stack[-1][0] == "str":
                show(stack[-1][1])
            stack = []
        elif op == '"':
            tm = [tm[0], tm[1], tm[2], tm[3], tm[4], tm[5] - leading]
            if stack and isinstance(stack[-1], tuple) and stack[-1][0] == "str":
                show(stack[-1][1])
            stack = []
        elif op == "q":
            ctm_stack.append(list(ctm))
            stack = []
        elif op == "Q":
            if ctm_stack:
                ctm = ctm_stack.pop()
            stack = []
        elif op == "cm":
            if len(nums) >= 6:
                m = [float(v) for v in nums[-6:]]
                ctm = [
                    m[0] * ctm[0] + m[2] * ctm[1],
                    m[1] * ctm[0] + m[3] * ctm[1],
                    m[0] * ctm[2] + m[2] * ctm[3],
                    m[1] * ctm[2] + m[3] * ctm[3],
                    m[0] * ctm[4] + m[2] * ctm[5] + m[4],
                    m[1] * ctm[4] + m[3] * ctm[5] + m[5],
                ]
            stack = []
        else:
            stack = []
    flush()
    # split runs into words
    out = []
    for item in words:
        txt, x0, y0, x1, y1 = item[0], item[1], item[2], item[3], item[4]
        wh = item[5] if len(item) > 5 else max(1.0, y1 - y0)
        n = len(txt)
        if n == 0:
            continue
        step = (x1 - x0) / n
        for m in re.finditer(r"\S+", txt):
            start, end = m.start(), m.end()
            out.append({"t": m.group(), "x0": x0 + start * step, "y0": y0,
                        "x1": x0 + end * step, "y1": y1, "size": wh,
                        "font": None, "bold": False})
    return out


# --------------------------------------------------------------------------- api


def extract(path):
    with open(path, "rb") as fh:
        data = fh.read()
    doc = Document(data)
    raw_pages = doc.pages()
    pages = []
    for idx, (page, inherited) in enumerate(raw_pages):
        w, h, ox, oy = doc.page_box(page, inherited)
        res = doc.page_resources(page, inherited)
        raw_fonts = doc.get(res.get("Font")) or {}
        fonts = {}
        if isinstance(raw_fonts, dict):
            for name, ref in raw_fonts.items():
                try:
                    fonts[name] = Font(doc, ref)
                except Exception:
                    fonts[name] = None
        try:
            content = doc.page_content(page, inherited)
            words = extract_content(content, fonts, w, h)
        except Exception:
            words = []
        pages.append({"index": idx + 1, "width": w, "height": h, "words": words,
                      "images": 0})
    return {"pages": pages, "backend": "pdfmini", "meta": {"stdlib_fallback": True}}


if __name__ == "__main__":
    import json
    import sys
    d = extract(sys.argv[1])
    print(json.dumps({"pages": len(d["pages"]),
                      "words": sum(len(p["words"]) for p in d["pages"])}, indent=2))
