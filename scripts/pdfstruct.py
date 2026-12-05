#!/usr/bin/env python3
"""pdfstruct - turn a research PDF into a structured, evidence-anchored result.

Usage
  python3 pdfstruct.py probe  --pdf PAPER.pdf [--json]
  python3 pdfstruct.py run    --pdf PAPER.pdf --out OUTDIR [--case case.json]
                              [--backend NAME] [--preview]
  python3 pdfstruct.py selfcheck --result OUTDIR/result.json

`run` writes result.json, blocks.json, tables.json, evidence.md and (with
--preview) page PNGs next to each other.  Every structural claim carries a page
number and a bounding box; nothing is filled in by guessing.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import backends  # noqa: E402
import emit      # noqa: E402
import layout    # noqa: E402


def _read_case(path):
    if not path:
        return None, None
    with open(path, "r", encoding="utf-8") as fh:
        case = json.load(fh)
    case_id = (case.get("case_id") or case.get("id") or case.get("name")
               or os.path.splitext(os.path.basename(path))[0])
    return case, case_id


def probe(path):
    info = {
        "file": os.path.basename(path),
        "bytes": os.path.getsize(path),
        "backends_available": backends.available_backends(),
        "tools": {"pdftotext": bool(shutil.which("pdftotext")),
                  "pdftoppm": bool(shutil.which("pdftoppm")),
                  "tesseract": bool(shutil.which("tesseract"))},
    }
    try:
        doc = backends.extract(path)
        pages = doc["pages"]
        info.update({
            "pages": len(pages),
            "backend_used": doc["backend"],
            "words": doc["meta"].get("words", 0),
            "chars": sum(len(w["t"]) for p in pages for w in p["words"]),
            "text_layer": any(p["words"] for p in pages),
            "pages_without_text": [p["index"] for p in pages if not p["words"]],
            "page_size": [round(pages[0]["width"], 1), round(pages[0]["height"], 1)] if pages else None,
            "images_on_page1": pages[0]["images"] if pages else 0,
            "encrypted": False,
        })
    except Exception as exc:
        info.update({"error": str(exc), "text_layer": False})
    return info


def run(path, out_dir, case_path=None, backend=None, preview=False):
    t0 = time.time()
    case, case_id = _read_case(case_path)
    doc = backends.extract(path, backend)
    laid = layout.analyze(doc)
    cov = layout.coverage_report(doc, laid)
    front, front_notes = emit.detect_front_matter(laid["blocks"])
    contract, unknown_fields = emit.build_contract(case, doc, laid, front, path)
    result = emit.assemble(doc, laid, case_id or "case", path, contract, front_notes,
                           cov, doc["backend"],
                           extra={"change_records": [{
                               "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                               "change": "initial extraction",
                               "detail": "%d pages, backend=%s, %d chars"
                                         % (len(doc["pages"]), doc["backend"], cov["chars_total"])}]})
    result["uncertainty"].extend(unknown_fields)
    result["contract"] = contract
    result["runtime_seconds"] = round(time.time() - t0, 2)

    paths = emit.write_outputs(result, out_dir, laid)
    with open(os.path.join(out_dir, "evidence.md"), "w", encoding="utf-8") as fh:
        fh.write(_evidence_md(result, laid))

    if preview:
        try:
            made = _render_previews(path, out_dir, max_pages=3)
            result["previews"] = made
            with open(paths["result.json"], "w", encoding="utf-8") as fh:
                json.dump(result, fh, ensure_ascii=False, indent=2)
        except Exception as exc:
            result["previews"] = []
            result["notes"].append("preview rendering skipped: %s" % exc)

    return result, paths


def _render_previews(pdf_path, out_dir, max_pages=3):
    """Real rendered page images (only if a renderer exists on this machine)."""
    made = []
    pdir = os.path.join(out_dir, "preview")
    os.makedirs(pdir, exist_ok=True)
    try:
        import pymupdf  # noqa: F401
        fitz = pymupdf
    except Exception:
        try:
            import fitz
        except Exception:
            fitz = None
    if fitz is not None:
        doc = fitz.open(pdf_path)
        for i in range(min(max_pages, doc.page_count)):
            pix = doc[i].get_pixmap(dpi=110)
            p = os.path.join(pdir, "page-%02d.png" % (i + 1))
            pix.save(p)
            made.append(os.path.relpath(p, out_dir))
        doc.close()
        return made
    exe = shutil.which("pdftoppm")
    if exe:
        for i in range(1, max_pages + 1):
            prefix = os.path.join(pdir, "page")
            subprocess.run([exe, "-f", str(i), "-l", str(i), "-r", "110", "-png",
                            pdf_path, prefix], check=False, timeout=120)
            for f in os.listdir(pdir):
                if f.startswith("page") and f.endswith(".png"):
                    rel = os.path.join("preview", f)
                    if rel not in made:
                        made.append(rel)
        return made
    return made


def _evidence_md(result, laid):
    lines = ["# Evidence map - %s" % result["case_id"], ""]
    lines.append("Input: `%s` - %d pages - backend `%s` - %d characters."
                 % (result["input"]["file"], result["input"]["pages"],
                    result["input"]["backend"], result["input"]["chars_total"]))
    lines.append("")
    lines.append("Coordinates are PDF points with the origin at the top-left; page numbers are 1-based.")
    lines.append("")
    doc = result["document"]
    lines.append("## Front matter")
    for key in ("title", "authors", "affiliations"):
        v = doc.get(key)
        lines.append("- **%s**: %s" % (key, v if v else "_not found_"))
    if doc.get("abstract"):
        lines.append("- **abstract**: %s" % doc["abstract"][:400])
    lines.append("")
    lines.append("## Sections")
    for s in result["sections"]:
        lines.append("- `p%d` %s%s  (bbox %s)" % (
            s["page"], ("  " * (s["level"] - 1)),
            ("%s " % s["number"] if s["number"] else "") + s["title"], s["bbox"]))
    lines.append("")
    lines.append("## Tables")
    for t in result["tables"]:
        lines.append("- `p%d` %d x %d  (bbox %s)" % (t["page"], t["n_rows"], t["n_cols"], t["bbox"]))
        for row in t["rows"][:3]:
            lines.append("  - " + " | ".join(c or "·" for c in row))
    if not result["tables"]:
        lines.append("- none detected")
    lines.append("")
    lines.append("## Figures / captions")
    for f in result["figures"]:
        lines.append("- `p%d` %s: %s" % (f["page"], f["label"] or "?", f["caption"][:120]))
    if not result["figures"]:
        lines.append("- none detected")
    lines.append("")
    lines.append("## Equations")
    for e in result["equations"]:
        lines.append("- `p%d` (%s) %s" % (e["page"], e["number"] or "-", e["text"][:120]))
    if not result["equations"]:
        lines.append("- none detected")
    lines.append("")
    lines.append("## Page furniture excluded from the body")
    for f in result["furniture"][:20]:
        lines.append("- `p%d` %s: %s" % (f["page"], f["kind"], f["text"][:80]))
    lines.append("")
    lines.append("## Coverage")
    c = result["coverage"]
    lines.append("- %d of %d characters reached a block (%.1f%%)"
                 % (c["chars_in_blocks"], c["chars_total"], c["ratio"] * 100))
    lines.append("")
    lines.append("## Uncertainty")
    for u in result["uncertainty"] or [{"kind": "-", "detail": "none recorded"}]:
        lines.append("- **%s**: %s" % (u["kind"], u["detail"]))
    return "\n".join(lines) + "\n"


def selfcheck(result_path):
    """Mechanical checks a reviewer can rerun; exits 1 when a hard check fails."""
    with open(result_path, "r", encoding="utf-8") as fh:
        r = json.load(fh)
    hard, soft = [], []
    if r.get("schema") != emit.SCHEMA:
        hard.append("schema is %r, expected %r" % (r.get("schema"), emit.SCHEMA))
    if not r.get("case_id"):
        hard.append("case_id missing")
    if r.get("status") not in ("ok", "partial", "unreadable"):
        hard.append("status %r is not one of ok/partial/unreadable" % r.get("status"))
    if "evidence" not in r or "page_number_base" not in r.get("evidence", {}):
        hard.append("evidence block missing")
    for key in ("sections", "tables", "figures", "equations"):
        for item in r.get(key, []):
            if "page" not in item or "bbox" not in item:
                hard.append("%s entry without page/bbox: %r" % (key, item)[:120])
                break
    cov = r.get("coverage") or {}
    if cov.get("chars_total"):
        if cov.get("ratio", 0) < 0.75:
            soft.append("coverage %.2f below 0.75" % cov["ratio"])
    if r.get("status") == "ok" and not r.get("sections"):
        soft.append("status ok but no sections were recognised")
    if r.get("contract"):
        empty = [k for k, v in r["contract"].items() if v is None]
        if empty:
            soft.append("contract fields left null: " + ", ".join(empty))
    report = {"ok": not hard, "errors": hard, "warnings": soft,
              "counts": {k: len(r.get(k) or []) for k in
                         ("sections", "tables", "figures", "equations", "references")},
              "status": r.get("status")}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if not hard else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description="PDF -> evidence-anchored structure")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p1 = sub.add_parser("probe", help="report traits before trusting any extraction")
    p1.add_argument("--pdf", required=True)
    p1.add_argument("--json", action="store_true")

    p2 = sub.add_parser("run", help="full pipeline into OUTDIR")
    p2.add_argument("--pdf", required=True)
    p2.add_argument("--out", required=True)
    p2.add_argument("--case", default=None)
    p2.add_argument("--backend", default=None)
    p2.add_argument("--preview", action="store_true")

    p3 = sub.add_parser("selfcheck", help="validate a produced result.json")
    p3.add_argument("--result", required=True)

    args = ap.parse_args(argv)
    if args.cmd == "probe":
        info = probe(args.pdf)
        if args.json:
            print(json.dumps(info, ensure_ascii=False, indent=2))
        else:
            for k, v in info.items():
                print("%-20s %s" % (k, v))
        return 0
    if args.cmd == "run":
        result, paths = run(args.pdf, args.out, args.case, args.backend, args.preview)
        print(json.dumps({"out": os.path.abspath(args.out), "status": result["status"],
                          "pages": result["input"]["pages"],
                          "sections": len(result["sections"]),
                          "tables": len(result["tables"]),
                          "figures": len(result["figures"]),
                          "coverage": result["coverage"]["ratio"],
                          "files": sorted(os.path.basename(p) for p in paths.values())},
                         ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "selfcheck":
        return selfcheck(args.result)
    return 2


if __name__ == "__main__":
    sys.exit(main())
