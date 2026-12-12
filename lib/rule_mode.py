"""segmenter.py --mode rule: model-free segmentation of site forms (lib/rule_segmenter.py) with each package's year,
recorder and organization (lib/inv_metadata.py).

Same run folder and files as the LLM modes, so site_coder and site_attribute_extractor read it unchanged:
  rule__<trinomial>.segments.json, segments.csv, segmentation_map.md, inventory.csv, run_metadata.json
plus segment_map.csv (the KNF segment map schema of site_form_segment_maps, with the fields below as extra
columns) and investigations.csv (one row per package: year with its source and confidence, recorder, organization, and
which fields the Clef vote should settle: segmenter_clef/investigation_metadata_clef.py).

Each segment carries segment_id (12 hex characters from trinomial and page range; coders key on it) and keeps the
fields the LLM modes write (label, year, pages, form_pages, narrative_pages, nrhp_pages)
and adds: year_basis (form_date | fieldwork), year_source, year_confidence, form_date_year, fieldwork_year (each
with source/confidence), recorded_by, organization, organization_source, kind, duplicate_of,
start_stamp, page_types, needs_vote, candidates.

Needs pdf_ocr's ocr_docling.json beside text_docling.txt (page-count stamps are read by position). Without it the
document is segmented on first-page cues alone and its file says "geometry": false.
"""
from __future__ import annotations

import csv
import hashlib
import json
import time
from datetime import datetime, timezone
from pathlib import Path

import inv_metadata as im
import rule_segmenter as rs
from inventory import write_inventory_csv
from page_parser import parse_pages
from reporter import append_segmentation_map, append_segments_csv

PREFIX = "rule"
INV_FIELDS = ["segment_id", "trinomial", "package", "first_page", "last_page", "kind", "duplicate_of", "year", "year_basis",
              "year_source", "year_confidence", "form_date_year", "form_date_confidence", "fieldwork_year",
              "fieldwork_source", "fieldwork_confidence", "recorded_by", "organization", "organization_source", "needs_vote"]


MAP_FIELDS = ["segment_id", "trinomial", "seg_idx", "segment_label", "year", "pages_idx0", "n_pages", "year_basis", "form_date_year",
              "fieldwork_year", "year_source", "year_confidence", "recorded_by", "organization", "kind",
              "duplicate_of", "form_pages_idx0", "narrative_pages_idx0", "nrhp_pages_idx0"]


def segment_map_rows(trinomial: str, segments: list[dict]) -> list[dict]:
    """One row per package in the KNF segment map schema (site_form_segment_maps: trinomial, seg_idx, segment_label,
    year, pages_idx0 ';'-separated and 0-indexed, n_pages), plus the rule/Clef fields."""
    j = lambda ps: ";".join(str(p) for p in ps or [])
    v = lambda x: "" if x is None else x
    return [{"segment_id": s.get("segment_id", ""), "trinomial": trinomial, "seg_idx": i, "segment_label": s["label"], "year": v(s.get("year")),
             "pages_idx0": j(s["pages"]), "n_pages": len(s["pages"]), "year_basis": v(s.get("year_basis")),
             "form_date_year": v(s.get("form_date_year")), "fieldwork_year": v(s.get("fieldwork_year")),
             "year_source": v(s.get("year_source")), "year_confidence": v(s.get("year_confidence")),
             "recorded_by": v(s.get("recorded_by")), "organization": v(s.get("organization")),
             "kind": v(s.get("kind")), "duplicate_of": v(s.get("duplicate_of")),
             "form_pages_idx0": j(s.get("form_pages")), "narrative_pages_idx0": j(s.get("narrative_pages")),
             "nrhp_pages_idx0": j(s.get("nrhp_pages"))} for i, s in enumerate(segments)]


def segment_id(trinomial: str, pages: list[int]) -> str:
    """12 hex characters from trinomial and page range: unique in the corpus (packages never share pages), and the
    same on every rerun that finds the same boundaries, whatever year or label the package gets."""
    return hashlib.sha1(f"{trinomial}|{pages[0]}|{pages[-1]}".encode()).hexdigest()[:12]


def _load(entry: dict):
    """(ocr pages, n_pages, page heights, geometry?) for one document."""
    d = entry["txt"].parent
    f = d / "ocr_docling.json"
    ocr, geometry = [], f.exists()
    if geometry:
        try:
            ocr = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            geometry = False
    if not geometry:
        ocr = [{"page_index": p, "text_lines": [], "full_text": t} for p, t in parse_pages(entry["txt"]).items()]
    heights, n = None, (max(pg["page_index"] for pg in ocr) + 1) if ocr else 0
    if entry.get("pdf"):
        try:
            import pymupdf
            with pymupdf.open(entry["pdf"]) as doc:
                n, heights = len(doc), [pg.rect.height for pg in doc]
        except Exception:
            pass
    return ocr, n, heights, geometry


def run(groups: dict, trinomials: list[str], run_dir: Path, git_sha: str) -> None:
    started, t0 = datetime.now(timezone.utc), time.monotonic()
    docs = []
    for trinomial in trinomials:
        entry = groups[trinomial]
        ocr, n, heights, geometry = _load(entry)
        if not n:
            print(f"  [warn] {trinomial}: no pages")
            continue
        text = {pg["page_index"]: pg["full_text"] for pg in ocr}
        seg = rs.segment(ocr, n, heights)
        meta = im.investigation_metadata(seg["packages"], text, seg["page_types"])
        docs.append((trinomial, entry, seg, meta, text, geometry))
    n_filled = im.fill_org_from_recorders([m for d in docs for m in d[3]])

    inventory, timings, map_rows = [], [], []
    inv_csv = (run_dir / "investigations.csv").open("w", newline="", encoding="utf-8")
    w = csv.DictWriter(inv_csv, fieldnames=INV_FIELDS)
    w.writeheader()
    for trinomial, entry, seg, meta, text, geometry in docs:
        segments = []
        for k, (pkg, m) in enumerate(zip(seg["packages"], meta)):
            pages = pkg["pages"]
            segments.append({
                "segment_id": segment_id(trinomial, pages),
                "label": m["label"], "year": m["year"], "pages": pages,
                **rs.page_roles(pages, seg["page_types"], text),
                "year_basis": m["year_basis"], "year_source": m["year_source"], "year_confidence": m["year_confidence"],
                "form_date_year": m["form_date_year"], "form_date_confidence": m["form_date_confidence"],
                "fieldwork_year": m["fieldwork_year"], "fieldwork_source": m["fieldwork_source"],
                "fieldwork_confidence": m["fieldwork_confidence"], "year_ranked": m["year_ranked"],
                "recorded_by": m["recorded_by"], "organization": m["organization"],
                "organization_source": m.get("organization_source", "none"),
                "kind": pkg["kind"], "duplicate_of": pkg["duplicate_of"], "start_stamp": pkg["start_stamp"],
                "page_types": [seg["page_types"][p] for p in pages], "needs_vote": m["needs_vote"],
                "candidates": m["candidates"], "_source_file": entry["txt"].name,
            })
            w.writerow({"segment_id": segments[-1]["segment_id"], "trinomial": trinomial, "package": k, "first_page": pages[0], "last_page": pages[-1],
                        "kind": pkg["kind"], "duplicate_of": "" if pkg["duplicate_of"] is None else pkg["duplicate_of"],
                        **{f: m.get(f) if m.get(f) is not None else "" for f in
                           ("year", "year_basis", "year_source", "year_confidence", "form_date_year",
                            "form_date_confidence", "fieldwork_year", "fieldwork_source", "fieldwork_confidence",
                            "recorded_by", "organization", "organization_source")},
                        "needs_vote": ";".join(m["needs_vote"])})
        seg_file = run_dir / f"{PREFIX}__{trinomial}.segments.json"
        at = datetime.now().isoformat(timespec="seconds")
        seg_file.write_text(json.dumps({
            "trinomial": trinomial, "segmented_at": at, "mode": "rule", "effective_mode": "rule",
            "fallback_from_vision": False, "text_model": None, "vision_model": None,
            "method": "geometry rule: page-count stamps + first-page cues (lib/rule_segmenter.py); "
                      "year/recorder/organization by field label (lib/inv_metadata.py)",
            "geometry": geometry, "page_trace": seg["trace"], "segments": segments,
        }, indent=2, ensure_ascii=False), encoding="utf-8")
        append_segments_csv(run_dir, trinomial, segments, model=PREFIX)
        map_rows += segment_map_rows(trinomial, segments)
        append_segmentation_map(run_dir, trinomial, segments, seg_model="rule (no model)", seg_type="site_form")
        timings.append({"trinomial": trinomial, "investigations": len(segments)})
        inventory.append({"run_id": run_dir.name, "tool": "site_form_segmenter:forms", "model": PREFIX,
                          "file_name": seg_file.name, "file_path": str(seg_file), "source_input": entry["txt"].name,
                          "prompt_file": "none (rule)", "prompt_snapshot_key": "none", "temperature": "n/a",
                          "num_ctx": "n/a", "chunk_strategy": "n/a", "produced_at": at,
                          "output_file_path": str(seg_file)})
    inv_csv.close()
    with (run_dir / "segment_map.csv").open("w", newline="", encoding="utf-8") as fh:
        mw = csv.DictWriter(fh, fieldnames=MAP_FIELDS)
        mw.writeheader()
        mw.writerows(map_rows)
    write_inventory_csv(run_dir, inventory)
    pk = [m for d in docs for m in d[3]]
    summary = {
        "documents": len(docs), "packages": len(pk),
        "without_geometry": sum(not d[5] for d in docs),
        "year": sum(m["year"] is not None for m in pk),
        "year_confidence": {c: sum(m["year_confidence"] == c for m in pk)
                            for c in ("high", "medium", "ambiguous", "low", "none")},
        "recorded_by": sum(bool(m["recorded_by"]) for m in pk),
        "organization": sum(bool(m["organization"]) for m in pk),
        "organization_from_recorder_history": n_filled,
        "needs_vote": sum(bool(m["needs_vote"]) for m in pk),
    }
    (run_dir / "run_metadata.json").write_text(json.dumps({
        "run_id": run_dir.name, "git_sha": git_sha, "started_at": started.isoformat(),
        "completed_at": datetime.now(timezone.utc).isoformat(), "elapsed_seconds": round(time.monotonic() - t0, 1),
        "mode": "rule", "text_model": None, "vision_model": None, "n_sites_processed": len(docs),
        "summary": summary, "site_timings": timings}, indent=2), encoding="utf-8")
    print(json.dumps(summary, indent=1))
