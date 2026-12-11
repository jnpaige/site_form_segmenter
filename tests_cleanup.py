"""Plain-assert tests for lib/cleanup.py:  uv run python tests_cleanup.py"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent / "lib"))
from cleanup import resolve_overlaps, merge_formless, preceding_investigation, starts_with_site_record
from page_parser import build_page_preview

# overlap: page 3 claimed by both; second investigation starts at 2 -> keeps it
a = {"label": "A", "year": 1990, "pages": [0, 1, 2, 3]}
b = {"label": "B", "year": 2000, "pages": [2, 3, 4]}   # starts at 2
inv = [a, b]; n = resolve_overlaps(inv)
assert a["pages"] == [0, 1] and b["pages"] == [2, 3, 4] and len(n) == 2, (a, b)

# page before every start -> earliest investigation
assert preceding_investigation([{"pages": [5, 6]}, {"pages": [9]}], 1)["pages"] == [5, 6]

# formless undated narrative page merges into preceding, roles unioned
segs = [
    {"label": "1990 Survey", "year": 1990, "pages": [0, 1, 2], "form_pages": [0], "narrative_pages": [1], "nrhp_pages": []},
    {"label": "Narrative Page", "year": None, "pages": [3], "form_pages": [], "narrative_pages": [3], "nrhp_pages": []},
    {"label": "2005 Update", "year": 2005, "pages": [4, 5], "form_pages": [4], "narrative_pages": [], "nrhp_pages": []},
]
notes = merge_formless(segs)
assert len(segs) == 2 and segs[0]["pages"] == [0, 1, 2, 3] and segs[0]["narrative_pages"] == [1, 3], segs
assert segs[0]["merged_from"][0]["label"] == "Narrative Page"

# long dated formless segment: kept and flagged
segs = [
    {"label": "A", "year": 1990, "pages": [0, 1], "form_pages": [0], "narrative_pages": [], "nrhp_pages": []},
    {"label": "B", "year": 1995, "pages": [2, 3, 4, 5, 6], "form_pages": [], "narrative_pages": [3], "nrhp_pages": []},
]
merge_formless(segs)
assert len(segs) == 2 and "no_form_page_kept" in segs[1]["cleanup_flags"]

# nothing has a form page: never merge
segs = [{"label": "A", "year": None, "pages": [0], "form_pages": [], "narrative_pages": [], "nrhp_pages": []},
        {"label": "B", "year": None, "pages": [1], "form_pages": [], "narrative_pages": [], "nrhp_pages": []}]
merge_formless(segs); assert len(segs) == 2

# non-contiguous flagged
segs = [{"label": "A", "year": 1990, "pages": [0, 2], "form_pages": [0], "narrative_pages": [], "nrhp_pages": []}]
merge_formless(segs); assert segs[0]["cleanup_flags"] == ["non_contiguous"]

assert starts_with_site_record("LOUISIANA SITE RECORD FORM\nSite Number 16GR1")
assert not starts_with_site_record("Photograph 3. View to north")

# preview marker: off by default, on when asked
pg = {0: "", 1: "x" * 100, 2: "tiny"}
assert "NO OCR TEXT" not in build_page_preview(pg)
pv = build_page_preview(pg, empty_marker_chars=40)
assert pv.count("[NO OCR TEXT]") == 2, pv
print("ok")

# ---- gapfill / segmenter integration with a stubbed model --------------------
import segmenter as S
cfg = {"text_model": "x", "vision_model": "x", "base_url": "http://localhost:11434", "temperature": 0,
       "timeout": 1, "num_ctx_min": 8192, "num_ctx_max": 32768, "prompt_set": "v2", "cleanup": True}
sd = Path(__file__).parent / "segment_types"
text = {0: "LOUISIANA SITE RECORD FORM site 16XX1 recorded 1990 " + "x" * 50, 1: "narrative " * 20,
        2: "", 3: "Reference Form State of Louisiana", 4: "LOUISIANA SITE RECORD FORM 2005 " + "y" * 50, 5: "narrative " * 20, 6: ""}

def run(stub, invs):
    S.extract_json = lambda **kw: stub
    return S._fill_coverage_gaps("T", invs, text, cfg, sd, 3000)

mk = lambda: [{"label": "1990 Survey", "year": 1990, "pages": [0, 1]}, {"label": "2005 Update", "year": 2005, "pages": [4, 5]}]
# model invents a null-year "Reference Form" investigation for pages 2-3 -> attached to preceding
r = run([{"attach_to": None, "label": "Reference Form", "year": None, "pages": [2, 3]}], mk())
assert [i["pages"] for i in r] == [[0, 1, 2, 3], [4, 5, 6]], r
# attach_to id honoured, even for a tail page
r = run([{"attach_to": 1, "pages": [2, 3]}], mk())
assert [i["pages"] for i in r] == [[0, 1], [2, 3, 4, 5, 6]], r
# a real new site record form header is believed
t2 = dict(text); text[2] = "UPDATE FORM site record 1999"
r = run([{"attach_to": None, "label": "1999 Update", "year": 1999, "pages": [2, 3]}], mk())
assert any(i["label"] == "1999 Update" for i in r), r
text.clear(); text.update(t2)
# unsorted model order is sorted when cleanup is on and nothing was missing
inv = [{"label": "B", "year": 2005, "pages": [4, 5, 6]}, {"label": "A", "year": 1990, "pages": [0, 1, 2, 3]}]
r = run([], inv); assert [i["label"] for i in r] == ["A", "B"]
# v1 behaviour untouched: same input stays unsorted
cfg_v1 = dict(cfg, prompt_set="v1", cleanup=False)
S.extract_json = lambda **kw: []
inv = [{"label": "B", "year": 2005, "pages": [4, 5, 6]}, {"label": "A", "year": 1990, "pages": [0, 1, 2, 3]}]
r = S._fill_coverage_gaps("T", inv, text, cfg_v1, sd, 3000); assert [i["label"] for i in r] == ["B", "A"]
# prompt path resolution
assert S._prompt_path(sd, "v2", "site_form_pass1_boundaries.txt").parent.name == "v2"
assert S._prompt_path(sd, "v2", "site_form_pass2_form_page.txt").parent.name == "segment_types"
assert S._prompt_path(sd, "v1", "site_form_pass1_boundaries.txt").parent.name == "segment_types"
print("integration ok")
