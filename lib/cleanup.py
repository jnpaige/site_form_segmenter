"""Deterministic clean-up for site-form segmentation (prompt_set v2).

Everything here is exact and model-free. It exists because a hand review of the
09b6e76 KNF segmentation found that most errors were map, photo, reference and
narrative-continuation pages split off from, or attached to the wrong,
investigation, and a model is the wrong tool for enforcing "every page once,
every investigation has a form page".

An investigation is a dict {"label", "year", "pages": [...]}; after passes 2-4 it
also has "form_pages", "narrative_pages", "nrhp_pages".

Two stages, called from segmenter.py:
  resolve_overlaps(investigations)       after pass 1 + gapfill, before passes 2-4
  merge_formless(segments)               after passes 2-4
Both are no-ops on a clean input and return a list of human-readable notes.
"""
from __future__ import annotations

import re

# A page that opens an investigation carries one of these headers. Used only to
# decide whether a model-proposed NEW investigation in gapfill is believable.
# Deliberately strict: "State of Louisiana" and the trinomial appear on every
# supplemental LACAD form too, so they do not count. A false miss only attaches
# the page to the preceding investigation, which is the safe error.
SITE_RECORD_HEADER = re.compile(r"site\s+record\s+form|update\s+form", re.IGNORECASE)

# merge_formless: a segment with no site-record-form page is merged into its
# neighbour when it is undated or short. A longer dated segment with no form
# page is kept and flagged, because it may be a real older investigation whose
# form page pass 2 missed.
SHORT_PAGES = 3


def starts_with_site_record(text: str) -> bool:
    return bool(SITE_RECORD_HEADER.search(text[:600] if text else ""))


def preceding_investigation(investigations: list[dict], page: int):
    """The investigation with the latest first page at or before `page`;
    if none starts that early, the one with the earliest first page."""
    live = [i for i in investigations if i.get("pages")]
    if not live:
        return None
    before = [i for i in live if min(i["pages"]) <= page]
    if before:
        return max(before, key=lambda i: min(i["pages"]))
    return min(live, key=lambda i: min(i["pages"]))


def resolve_overlaps(investigations: list[dict]) -> list[str]:
    """A page claimed by two investigations stays with the one that starts
    latest at or before it (maps and photos follow the form they illustrate).
    Mutates in place. Investigations left with no pages are removed."""
    notes: list[str] = []
    owners: dict[int, list[dict]] = {}
    for inv in investigations:
        for p in inv.get("pages", []):
            owners.setdefault(p, []).append(inv)
    for p, invs in sorted(owners.items()):
        if len(invs) < 2:
            continue
        keep = preceding_investigation(invs, p)
        for inv in invs:
            if inv is not keep:
                inv["pages"] = [q for q in inv["pages"] if q != p]
        notes.append(f"page {p} claimed by {len(invs)} investigations; kept with '{keep.get('label')}'")
    investigations[:] = [i for i in investigations if i.get("pages")]
    return notes


def _is_contiguous(pages: list[int]) -> bool:
    return not pages or sorted(pages) == list(range(min(pages), max(pages) + 1))


def merge_formless(segments: list[dict]) -> list[str]:
    """Merge segments that have no site record form page into a neighbour.

    Target = the segment before it in page order, else the one after. Roles are
    unioned, so a narrative page that had been split off is coded with the
    investigation it belongs to. Segments that are long and dated are kept and
    flagged. Never merges when every segment lacks a form page (nothing is a
    safe target). Mutates in place; returns notes."""
    notes: list[str] = []
    segments.sort(key=lambda s: min(s["pages"]) if s["pages"] else 0)
    has_form = [s for s in segments if s.get("form_pages")]
    if has_form and len(has_form) < len(segments):
        for s in list(segments):
            if s.get("form_pages") or s not in segments:
                continue
            small = (not s.get("year")) or len(s["pages"]) <= SHORT_PAGES
            if not small:
                s.setdefault("cleanup_flags", []).append("no_form_page_kept")
                notes.append(f"'{s['label']}' ({len(s['pages'])}p, {s.get('year')}) has no form page; kept, flagged")
                continue
            others = [t for t in segments if t is not s]
            before = [t for t in others if min(t["pages"]) < min(s["pages"])]
            target = (max(before, key=lambda t: min(t["pages"])) if before
                      else min(others, key=lambda t: min(t["pages"])))
            if not target.get("form_pages") and has_form:
                # prefer the nearest segment that does have a form page
                withform = [t for t in others if t.get("form_pages")]
                target = min(withform, key=lambda t: min(abs(min(s["pages"]) - q) for q in t["pages"]))
            for key in ("pages", "narrative_pages", "nrhp_pages"):
                target[key] = sorted(set(target.get(key, [])) | set(s.get(key, [])))
            target.setdefault("merged_from", []).append(
                {"label": s["label"], "year": s.get("year"), "pages": s["pages"]})
            segments.remove(s)
            notes.append(f"merged formless '{s['label']}' pages {s['pages']} into '{target['label']}'")
    for s in segments:
        if not _is_contiguous(s["pages"]):
            s.setdefault("cleanup_flags", []).append("non_contiguous")
            notes.append(f"'{s['label']}' pages are not contiguous")
    return notes
