"""Assemble the result.json the case contract asks for, with evidence on every claim.

Design rule: never invent a value. Anything the pipeline could not establish is
written as null and named in `uncertainty`, so a reviewer can see the difference
between "not in the paper" and "the parser failed".
"""

from __future__ import annotations

import json
import os
import re

SCHEMA = "pdfstruct/1.0"

ABSTRACT_START = re.compile(r"^\s*(abstract|摘\s*要)\b[\s:：.\-—]*", re.I)
AUTHOR_HINT = re.compile(r"\b(and|&)\b|,", re.I)
AFFIL_HINT = re.compile(r"(universit|institut|college|laborator|department|school|academy|"
                        r"大学|学院|研究所|实验室|系)", re.I)


def _clean(t):
    return re.sub(r"\s+", " ", (t or "").strip())


def detect_front_matter(blocks, page1_height=0):
    """Title / authors / affiliations / abstract from the first page flow."""
    first = [b for b in blocks if b["page"] == 1]
    if not first:
        return {}, []
    notes = []
    title_block = max(first[:6], key=lambda b: (b["size"], -b["y0"])) if first else None
    title = _clean(title_block["text"]) if title_block else None
    if title and len(title) < 8:
        notes.append("title block is shorter than expected; treated as a heading, not a title")

    idx = first.index(title_block) if title_block in first else 0
    authors, affiliations, abstract = None, None, None
    for b in first[idx + 1: idx + 5]:
        t = _clean(b["text"])
        if not t:
            continue
        if ABSTRACT_START.match(t):
            abstract = ABSTRACT_START.sub("", t) or t
            break
        if AFFIL_HINT.search(t):
            affiliations = t if affiliations is None else affiliations + " | " + t
        elif authors is None and len(t) < 220 and AUTHOR_HINT.search(t):
            authors = t
        elif authors is not None and len(t) < 160 and not AFFIL_HINT.search(t):
            authors = authors + " | " + t
    if abstract is None:
        for b in first:
            t = _clean(b["text"])
            if ABSTRACT_START.match(t):
                abstract = ABSTRACT_START.sub("", t) or t
                break
    if authors is None:
        notes.append("author line not found in the first page flow")
    if abstract is None:
        notes.append("abstract marker not found; abstract left null rather than guessed")
    return {"title": title, "authors": authors, "affiliations": affiliations,
            "abstract": abstract}, notes


def sections_flat(laid):
    out = []
    for i, s in enumerate(laid["sections"]):
        paras = s["paragraphs"]
        out.append({
            "index": i,
            "level": s["level"],
            "number": s["number"],
            "title": s["title"],
            "page": s["page"],
            "bbox": s["bbox"],
            "char_count": sum(len(p["text"]) for p in paras),
            "paragraphs": paras,
        })
    return out


def build_contract(case, doc, laid, front, path):
    """Map the case's own output_contract keys onto what the pipeline can support."""
    contract = {}
    unknowns = []
    src = (case or {}).get("output_contract") or (case or {}).get("expected_output") or {}
    if not isinstance(src, dict) or not src:
        return contract, unknowns

    haystack = {
        "title": front.get("title"),
        "authors": front.get("authors"),
        "affiliations": front.get("affiliations"),
        "affiliation": front.get("affiliations"),
        "abstract": front.get("abstract"),
        "sections": sections_flat(laid),
        "section": sections_flat(laid),
        "headings": [{"level": s["level"], "title": s["title"], "page": s["page"]}
                     for s in laid["sections"]],
        "tables": laid["tables"],
        "figures": laid["figures"],
        "figures_and_tables": laid["figures"] + laid["table_captions"],
        "equations": laid["equations"],
        "formulas": laid["equations"],
        "references": laid["references"],
        "bibliography": laid["references"],
        "page_count": len(doc["pages"]),
        "pages": len(doc["pages"]),
        "text": "\n\n".join(b["text"] for b in laid["blocks"]),
        "full_text": "\n\n".join(b["text"] for b in laid["blocks"]),
        "paragraphs": [b["text"] for b in laid["blocks"] if b["kind"] == "paragraph"],
        "keywords": None,
        "summary": None,
        "translation": None,
        "answers": None,
    }
    for key, spec in src.items():
        k = str(key)
        low = k.lower()
        value = haystack.get(low)
        if value is None:
            for cand in ("title", "abstract", "authors", "sections", "tables", "figures",
                         "equations", "references", "text"):
                if cand in low:
                    value = haystack.get(cand)
                    break
        if value is None:
            unknowns.append({"field": k, "reason": "no deterministic extractor for this field; "
                                                    "left null instead of guessing"})
            contract[k] = None
        else:
            contract[k] = value
    return contract, unknowns


def assemble(doc, laid, case_id, pdf_path, contract, front_notes, coverage, backend, extra=None):
    front, fnotes = detect_front_matter(laid["blocks"])
    notes = list(dict.fromkeys(list(fnotes) + list(front_notes)))
    status = "ok"
    uncertainty = []
    if coverage["chars_total"] == 0:
        status = "unreadable"
        uncertainty.append({"kind": "no_text_layer",
                            "detail": "no extractable characters; the PDF is probably a scan "
                                      "and needs the OCR route before any structural claim"})
    elif coverage["ratio"] < 0.85:
        status = "partial"
        uncertainty.append({"kind": "low_coverage",
                            "detail": "only %.1f%% of extracted characters reached a block; "
                                      "treat section boundaries as provisional"
                                      % (coverage["ratio"] * 100)})
    if not laid["sections"]:
        uncertainty.append({"kind": "no_headings",
                            "detail": "no numbered or keyword heading was recognised; the "
                                      "section list is empty rather than invented"})

    result = {
        "schema": SCHEMA,
        "case_id": case_id,
        "status": status,
        "input": {
            "file": os.path.basename(pdf_path),
            "pages": len(doc["pages"]),
            "backend": backend,
            "text_layer": coverage["chars_total"] > 0,
            "chars_total": coverage["chars_total"],
        },
        "document": front,
        "sections": sections_flat(laid),
        "tables": laid["tables"],
        "figures": laid["figures"],
        "table_captions": laid["table_captions"],
        "equations": laid["equations"],
        "references": laid["references"],
        "furniture": laid["furniture"],
        "layout": {
            "body_font_size": laid["body_size"],
            "columns_per_page": laid["columns"],
            "reading_order": "column bands, full-width separators split regions",
        },
        "coverage": coverage,
        "evidence": {
            "page_number_base": 1,
            "bbox_format": "pdf points, origin top-left, [x0, y0, x1, y1]",
            "block_unit": "one contiguous run of lines in one column",
        },
        "contract": contract,
        "uncertainty": uncertainty,
        "notes": notes,
        "change_records": (extra or {}).get("change_records", []),
    }
    return result


def write_outputs(result, out_dir, laid):
    os.makedirs(out_dir, exist_ok=True)
    paths = {}
    for name, payload in (
        ("result.json", result),
        ("blocks.json", {"schema": "pdfstruct-blocks/1", "case_id": result["case_id"],
                         "blocks": laid["blocks"]}),
        ("tables.json", {"schema": "pdfstruct-tables/1", "case_id": result["case_id"],
                         "tables": laid["tables"]}),
    ):
        p = os.path.join(out_dir, name)
        with open(p, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        paths[name] = p
    return paths
