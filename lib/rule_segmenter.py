"""Model-free site-form segmentation from pdf_ocr geometry: which pages belong to which investigation package.

The standard KNF segmenter since 2026-12-12 (segmenter.py --mode rule). Reads pdf_ocr's ocr_docling.json: per page,
text_lines with bboxes in PDF points (TOPLEFT on OCR'd scans, BOTTOMLEFT on pages read from a PDF text layer) and
full_text.

Package starts come from two cues:
  - the Division of Archaeology's page-count stamp, top right, "(2 of 5)", which OCR garbles ("(20f5)", "(126)",
    "2019" = 2 of 9). k == 1 opens a package, k > 1 never does, and the count carries over unstamped pages, so a map
    or narrative page inside a counted package stays with it. A Fort Polk inventory sheet that ends an older package
    is its last counted page.
  - otherwise a first-page cue: a form's first-page fields (other site designations / directions for reaching /
    locational data) with "site name" or "site record" near the top, or a consolidated occurrence record.

Scores (exact package partition): 28/30 on the documents it was tuned on, 20/20 held out, 99/100 random documents
on human review with the 1 unsure right on inspection; v1 (qwen2.5:14b, four LLM passes) scored 17/30 and 12/20.
Experiments and the LLM alternatives: segmenter_clef/experiments/oneshot_segmentation_2026-12-11.

Twin: segmenter_clef/lib/page_prefill.py (pre-fill for the page-labelling tool) carries the same stamp and cue
rules; change both together.
"""
from __future__ import annotations

import re

OF = re.compile(r"\(?\s*(\d{1,2}?)\s*(?:of|0f|o\s*f|°f|af|g|f|&|\.\(|o|/)\s*(\d{1,2})\s*\)?", re.I)
DIG = re.compile(r"^\(?(\d{3,4})\)?\(?$")      # "(126)" "(1044)" "2019": the "of" read as one or two digits
TRI = re.compile(r"\d{2}\s*[A-Z]{2,3}\s*\d+", re.I)

FIRST_FIELDS = re.compile(r"other\s+site\s+designation|(instructions|directions)\s+for\s+reaching|locational\s+data", re.I)
# Fort Polk comprehensive site inventory sheets end older packages, so only the consolidated occurrence record opens one.
OPENS = re.compile(r"consolidated\s+occurrence\s+record", re.I)
NOT_FIRST = re.compile(r"\(contd\)|site\s+evaluation|narrative|continuation|map\s+(form|page)|photograph|artifact\s+form|"
                       r"reference\s+form|date\s+of\s+photograph|drawn\s+by", re.I)

# Page types: what site_coder needs (form / narrative pages) plus enough to leave the rest out.
PAGE_TYPES = ["form", "narrative", "map", "photo", "table", "other"]
_TYPE_RULES = [   # first match wins; checked against the top of the page
    ("form", re.compile(r"comprehensive\s+site\s+inventory|consolidated\s+(occurrence|site)\s+record", re.I)),
    ("photo", re.compile(r"photograph(ic)?\s+(page|form|record)|date\s+of\s+photograph|overview\s+photo", re.I)),
    ("table", re.compile(r"reference\s+form|^\s*references\b|bibliograph|artifact\s+form|bag\s*#|"
                         r"shovel\s+test\s+(results|table)", re.I)),
    ("map", re.compile(r"map\s+(form|page)|quadrangle|aerial\s+photo|sketch\s+map|drawn\s+by|site\s+boundar|legend", re.I)),
    ("narrative", re.compile(r"narrative|continuation\s+(form|page)|site\s+abstract", re.I)),
    ("form", re.compile(r"\(contd\)|site\s+evaluation|site\s+description|curation|condition|records|"
                        r"collection\s+type", re.I)),
]
NRHP = re.compile(r"national\s+register|\bnrhp\b|eligib", re.I)
FORM_KIND = [("inventory", re.compile(r"comprehensive\s+site\s+inventory|consolidated\s+(occurrence|site)\s+record", re.I)),
             ("update", re.compile(r"update\s+form|site\s+record\s+update", re.I)),
             ("supplemental", re.compile(r"supplement", re.I)),
             ("site record", re.compile(r"site\s+record", re.I))]
DUPLICATE_JACCARD = 0.75   # first-page word overlap: copies of a package score 0.83-0.99, distinct ones <= 0.64


def stamp(lines: list[dict], height: float = 792.0):
    """(k, N) from a page's top-right OCR lines, or None. height (PDF points) places BOTTOMLEFT bboxes."""
    toks = []
    for x in lines:
        b = x["bbox"]
        top = height - b["t"] if b.get("origin") == "BOTTOMLEFT" else b["t"]
        if top < 90 and b["l"] > 300:
            toks += [s.strip() for s in x["text"].replace("<br>", "|").split("|")]
    for s in toks:
        s2 = TRI.sub(" ", s).strip()
        if not s2 or len(s2) > 10 or not re.search(r"\d.*\d", s2):   # a stamp is short and has two numbers
            continue
        m = (OF.fullmatch(s2) or OF.search(s2)) if re.search(r"of|0f|f|\(", s2, re.I) else None
        if m:
            k, n = int(m.group(1)), int(m.group(2))
            if 1 <= k <= n <= 30:
                return k, n
        m = DIG.match(s2.replace(" ", ""))
        if m:
            d = m.group(1)
            k, n = int(d[0]), int(d[-1])
            if 1 <= k <= n:
                return k, n
    return None


def first_page_cue(text: str) -> bool:
    head = text[:700]
    if NOT_FIRST.search(head[:250]):
        return False
    if OPENS.search(head[:300]):
        return True
    return bool(FIRST_FIELDS.search(head) and re.search(r"site\s*name|site\s+record", head[:400], re.I))


def page_type(text: str, starts: bool) -> str:
    if starts:
        return "form"
    head = text[:300]
    for name, rx in _TYPE_RULES:
        if rx.search(head):
            return name
    if len(text) > 1500:
        return "narrative"
    return "map" if len(text) < 700 else "other"


def form_kind(text: str) -> str:
    head = text[:400]
    return next((k for k, rx in FORM_KIND if rx.search(head)), "form")


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]{3,}", text.lower()))


def segment(ocr_pages: list[dict], n_pages: int, page_heights: list[float] | None = None) -> dict:
    """Packages of one document.

    ocr_pages: ocr_docling.json's list (page_index, text_lines, full_text); n_pages: the PDF's page count (OCR can
    be short a page or two; missing pages get no stamp or cue and stay with the package before them).
    Returns {"packages": [{"pages", "start_stamp", "kind", "duplicate_of"}], "page_types": [...], "trace": [...]}.
    """
    by_p = {pg["page_index"]: pg for pg in ocr_pages}
    text = {p: (by_p[p]["full_text"] if p in by_p else "") for p in range(n_pages)}
    starts, remaining, trace = [], 0, []
    for p in range(n_pages):
        pg = by_p.get(p)
        h = page_heights[p] if page_heights and p < len(page_heights) else 792.0
        st = stamp(pg["text_lines"], h) if pg else None
        cue = first_page_cue(text[p])
        if st and st[0] == 1 and remaining > 0 and not cue:
            st = None   # a stray "1 of N" inside a counted package is a misread, not a stamp
        if p == 0:
            start = True
        elif st:
            start = st[0] == 1 and (remaining == 0 or cue)
        elif remaining > 0:
            start = False
        else:
            start = cue
        if st:
            remaining = st[1] - st[0]
        elif remaining > 0:
            remaining -= 1
        if start:
            starts.append(p)
        trace.append({"page": p, "stamp": list(st) if st else None, "cue": cue})
    types = [page_type(text[p], p in starts) for p in range(n_pages)]
    packages, firsts = [], []
    for i, s in enumerate(starts):
        e = starts[i + 1] if i + 1 < len(starts) else n_pages
        w = _words(text[s])
        dup = next((j for j, v in enumerate(firsts) if w and v and len(w & v) / len(w | v) >= DUPLICATE_JACCARD), None)
        firsts.append(w)
        packages.append({"pages": list(range(s, e)), "start_stamp": trace[s]["stamp"], "kind": form_kind(text[s]),
                         "duplicate_of": dup})
    return {"packages": packages, "page_types": types, "trace": trace}


def page_roles(pages: list[int], types: list[str], text: dict[int, str]) -> dict:
    """site_coder's page roles for one package: form, narrative and NRHP pages."""
    form = [p for p in pages if types[p] == "form"]
    narrative = [p for p in pages if types[p] == "narrative"]
    nrhp = [p for p in pages if types[p] in ("form", "narrative") and NRHP.search(text.get(p, ""))]
    return {"form_pages": form, "narrative_pages": narrative, "nrhp_pages": nrhp}
