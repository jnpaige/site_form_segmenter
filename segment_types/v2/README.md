# v2 segmentation prompts (DRAFT, not run, not committed)

Written 2026-12-11 after a hand review of the 09b6e76 KNF segmentation (see site_form_segment_maps repo).
Replace `segment_types/site_form_pass1_boundaries.txt` and `site_form_pass1_gapfill.txt`. Passes 2-4 are unchanged.

## What changed and why
| Problem seen in 09b6e76 | v2 fix |
|---|---|
| "FORM or similar header" starts an investigation, so Reference/Artifact/Continuation/Site Map Form pages became segments | Start clue narrowed to a SITE RECORD FORM / UPDATE form or a report title page; "Form"-titled supplemental pages named as non-starts |
| "New author and/or date" fires on citations, photo credits, map legends | Listed as non-starts |
| Nothing said maps/photos/references attach to the form they follow | Stated as a hard rule; separated maps are matched by caption/year, else nearest earlier |
| Schema allowed `year: null` and nothing required a form page, so undated narrative pages became segments | Undated narrative page = continuation; year from the site record form; self-check that every investigation has a form or title page |
| No instruction to assign every page, so pass 1 dropped pages | "Every page exactly once" + self-check |
| Gapfill offered "a DISTINCT investigation" as an equal option and let it be null-year with any label | Default is ATTACH (to the candidate before the gap); new investigation only when the run starts with a site record form |
| Gapfill matched candidates by exact label string | Candidates carry an `id`; output uses `attach_to` |

## Code changes (made 2026-12-11; tested with a stubbed model, NOT yet run against a real model)
Switch: `prompt_set: v2` in the config (default `v1` = exactly the 09b6e76 behaviour, so old runs stay reproducible).
`cleanup: true/false` overrides the clean-up on its own. The run prints `Prompts : v2   cleanup: True`, and
`prompts.yaml` in the run folder snapshots the prompts actually used.
1. `_fill_coverage_gaps` (v2): candidates carry `id`; `attach_to` is honoured (label match kept as a fallback). A "new"
   group is accepted only if its first page contains "SITE RECORD FORM" or "UPDATE FORM" (strict on purpose: "State of
   Louisiana" and the trinomial are on every supplemental form too). Otherwise it joins the investigation that starts
   latest at or before it. Snap ties go to the PRECEDING investigation. The result is always sorted by first page.
2. `lib/page_parser.build_page_preview(empty_marker_chars=40)`: pages under 40 characters get a `[NO OCR TEXT]` line.
3. `lib/cleanup.py` (model-free):
   - `resolve_overlaps`, after pass 1 + gapfill: a page claimed twice stays with the investigation that starts latest at or before it.
   - `merge_formless`, after passes 2-4: a segment with no form page is merged into the preceding one (else the
     following one) when it is undated OR has 3 pages or fewer. Roles (`narrative_pages`, `nrhp_pages`) are unioned, so a
     split-off narrative page is coded with its investigation. The merge is recorded in `merged_from`. A longer dated
     segment with no form page is kept and flagged `no_form_page_kept` (it may be a real older investigation whose form
     page pass 2 missed). Nothing is merged if no segment has a form page. Non-contiguous spans are flagged `non_contiguous`.
   - Notes print as `[cleanup] ...` lines in the run log.
4. `tests_cleanup.py`: `uv run --with pyyaml --with requests python tests_cleanup.py`.

Not changed: passes 2-4 prompts, vision mode, `segments.csv` columns (the new `merged_from` / `cleanup_flags` keys appear only
in the `.segments.json` files).

## To test (needs Cabanerso: OCR text + Ollama)
Run the 100 hand-reviewed segments' forms with `prompt_set: v1` and `v2`, and score each against
`KNF_derived_data\site_form_coding\segment_review\segment_review.csv`. Also check how many segments `merge_formless` merges or
flags across the corpus, and read a sample of the merges before trusting the thresholds (3 pages, undated).

## Non-LLM scripts and functions in the site-form path (as of 09b6e76)
Upstream of segmentation
- `pdf_ocr` (separate repo): Surya + Docling OCR, writes `text_docling.txt` with `=== Page N ===` markers. OCR models, not an LLM.
- `2024_forms_text_dedup\` was built 2026-09-21 as a deduplicated copy; no script for it was found in these repos.

Inside `segmenter.py` (`site_form_segmenter`)
| piece | what it does | matters for errors? |
|---|---|---|
| `main` / `_make_run_dir` / `_git_sha` / `_slug` | config, run folder `<date>_<hhmm>_<sha>`, file naming | no |
| `lib/grouper.group_by_trinomial` | finds `text_docling.txt` per folder, trinomial by regex on folder name | duplicate-download folders (6 sites) |
| `lib/page_parser.parse_pages` | splits on `=== Page N ===` | page numbering = 0-based here |
| `lib/page_parser.build_page_preview` | truncates each page to N chars | text-poor photo/map pages appear empty to the model |
| `_adaptive_page_trunc`, `_estimate_num_ctx` | shrink per-page text and size context for long forms | long forms see less per page |
| `_segment_site_form` | glue; if pass 1 returns no valid JSON, falls back to ONE segment; drops investigations with no valid pages | quiet fallback |
| `_page_list` | filters model page lists to valid pages | does not resolve overlaps |
| `_contiguous_runs`, `_fill_coverage_gaps` (non-LLM parts) | finds unassigned pages, builds gapfill candidates (+/- 2 pages), merges by EXACT label, snaps leftovers to nearest segment by distance, sorts | exact-label merge, tie-break order, sort skipped when nothing was missing |
| `lib/reporter` | writes `segments.csv` and `segmentation_map.md` | no |
| `lib/inventory`, `generate_inventory.py` | run provenance csv, backfill | no |
| `lib/ollama_client` (`extract_json`, `_parse_json`, `assert_local_inference`) | transport and JSON repair | failed parse leads to the fallback above |
| `lib/pdf_renderer` | contact sheets for vision mode | not used in the corpus run (text mode) |

Downstream of segmentation
- `site_coder(_clef)/lib/segmenter.py`: `load_external_segments` (newest model file wins), `relevant_pages` = union of `form_pages`, `narrative_pages`, `nrhp_pages` (map, photo and reference pages never reach the coder), `assemble_segment_text`.
- `segmenter_clef/audit_segmentation.audit_deterministic`: exact counts of uncovered and doubly covered pages.
- `site_coder_clef/compare_to_human.py`: joins on (trinomial, pages).
- `segmenter_clef/review_segments.py`: human review (this project).

Other scripts in the repo are NOT part of the site-form path: `segment_glo_*`, `build_segments_from_anchors.py`, `segment_reports_pass0.py`, `segment_paper_units.py`, `classify_figures.py`, `migrate_sections_to_segments.py`.
