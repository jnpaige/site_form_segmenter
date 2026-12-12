#!/usr/bin/env python3
"""
site_form_segmenter — identify investigation boundaries and key page types in
Louisiana archaeological site form PDFs.

Three modes:
  rule   — the standard since 2026-12-12: no model. Package boundaries from page-count stamps and first-page cues
            in pdf_ocr's ocr_docling.json, page roles from page types, and each package's year, recorder and
            organization from labelled form fields (lib/rule_segmenter.py, lib/inv_metadata.py, lib/rule_mode.py).
            Writes rule__<trinomial>.segments.json plus investigations.csv.
  text   — 4-pass approach using the text_model on OCR text for all passes
  vision — vision_model for pass 1 (investigation boundaries via rendered PDF images),
            then text_model for passes 2–4 (form page, narrative, NRHP)

Each run creates its own, never-reused directory:
  runs/<YYYYMMDD_HHMM>_<gitsha>/

Every run directory is flat — no per-model subfolders. Output filenames are
prefixed with the model (or model pair) that actually produced them, since a
single run can mix models (e.g. a vision-mode trinomial that fell back to
text because no PDF was found):
  <mode_slug>__<trinomial>.segments.json

Per run directory:
  config.yaml          config snapshot (original filename preserved)
  prompts.yaml         every prompt used
  segmentation_map.md  human-readable page map (appended per site)
  segments.csv         machine-readable segment table (appended per site)
  run_metadata.json    run-level stats, including the chunking/context strategy
  inventory.csv        one row per output file: model, prompt, chunking, path
  <mode_slug>__<trinomial>.segments.json  full structured output per site

There is no cross-run resumability by design: every invocation gets its own
folder, and nothing is ever appended to or overwritten. If a run is
interrupted, re-run with --trinomial for the remaining sites — that run's
outputs land in a new folder, and run_metadata.json in each folder lets you
cross-reference which sites came from which run.

Usage:
    python segmenter.py                          # all sites, mode from config
    python segmenter.py --trinomial 16WN385      # single site
    python segmenter.py --mode text              # override mode
    python segmenter.py --mode vision            # override mode
    python segmenter.py --mode rule              # no model; needs ocr_docling.json beside text_docling.txt
    python segmenter.py --config config.yaml     # explicit config path
"""
import argparse
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).parent / "lib"))

from grouper       import group_by_trinomial
from page_parser   import parse_pages, build_page_preview
from pdf_renderer  import render_pages_to_contact_sheet
from ollama_client import extract_json, extract_json_vision, get_stats
from reporter      import append_segments_csv, append_segmentation_map
from inventory     import write_inventory_csv
from cleanup       import (resolve_overlaps, merge_formless, preceding_investigation,
                           starts_with_site_record)


def _check_pymupdf() -> bool:
    """Return True if PyMuPDF is importable in the current Python environment."""
    try:
        import pymupdf      # noqa: F401
        return True
    except ImportError:
        pass
    try:
        import fitz         # noqa: F401
        return True
    except ImportError:
        return False


_PYMUPDF_HINT = """\
[error] PyMuPDF is not installed in the current Python environment.
        Python: {python}

        Fix — activate this project's venv first:
          .venv\\Scripts\\activate        (Windows)
          source .venv/bin/activate      (Mac/Linux)
          python segmenter.py

        Or use uv run so the venv is selected automatically:
          uv run python segmenter.py

        If the venv doesn't exist yet:
          uv sync
          uv run python segmenter.py
"""


def _git_sha() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            stderr=subprocess.DEVNULL, cwd=Path(__file__).parent,
        ).decode().strip()
    except Exception:
        return "nogit"


def _make_run_dir(base: Path) -> Path:
    """Create a fresh, never-reused run directory <base>/<YYYYMMDD_HHMM>_<gitsha>.

    If another run already claimed that exact minute+sha (e.g. two quick
    invocations), suffix with -b, -c, ... rather than reusing the folder.
    """
    stamp = f"{datetime.now().strftime('%Y%m%d_%H%M')}_{_git_sha()}"
    base.mkdir(parents=True, exist_ok=True)
    candidate = base / stamp
    n = 0
    while True:
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            n += 1
            candidate = base / f"{stamp}-{chr(ord('a') + n - 1)}"


def _slug(s: str) -> str:
    return s.replace(":", "_").replace("/", "_").replace(".", "_")


def _apply_trinomial_file(groups: dict, list_path: Path, input_dir: Path) -> dict:
    """Filter `groups` to the trinomials named in `list_path`.

    One per line; blank lines and `#` comments ignored; case and surrounding
    whitespace normalised; duplicates collapsed. Same format site_coder's
    batch_coder.py accepts, so one list drives both tools.

    Names must be the trinomial KEY, not the folder name — a combined-form
    directory `16CL102_16CL191/` keys as `16CL102`, since group_by_trinomial
    takes the first regex match.

    A listed trinomial absent from input_dir is a hard error: silently
    segmenting fewer sites than asked for is the failure this flag prevents.
    """
    if not list_path.exists():
        sys.exit(f"[error] trinomial file not found: {list_path}")

    wanted, seen = [], set()
    for raw in list_path.read_text(encoding="utf-8").splitlines():
        name = raw.split("#", 1)[0].strip().upper()
        if name and name not in seen:
            seen.add(name)
            wanted.append(name)

    if not wanted:
        sys.exit(f"[error] no trinomials listed in {list_path}")

    absent = [t for t in wanted if t not in groups]
    if absent:
        shown = ", ".join(absent[:15])
        more = f" (+{len(absent) - 15} more)" if len(absent) > 15 else ""
        sys.exit(f"[error] {len(absent)} of {len(wanted)} trinomial(s) from {list_path.name} "
                 f"are not in\n        {input_dir}\n        {shown}{more}\n"
                 f"        (list the trinomial key, e.g. 16CL102 — not the folder name "
                 f"16CL102_16CL191)")

    print(f"Shard   : {list_path.name} — {len(wanted)} of {len(groups)} corpus sites")
    return {t: groups[t] for t in wanted}


def _make_output_encodable() -> None:
    """Stop a diagnostic print from being able to kill a multi-hour run.

    On Windows, a redirected stdout (`> run.log`) defaults to cp1252, so any
    print carrying non-cp1252 characters — OCR text, a model's response
    preview — raises UnicodeEncodeError from inside the print itself. That
    ended a 13-hour corpus segmentation at 63% on 2026-08-31. Console output
    is unaffected; only redirection triggers it, which is exactly how long
    runs are launched.
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass  # already-wrapped or non-reconfigurable stream: leave it


def main():
    _make_output_encodable()
    parser = argparse.ArgumentParser()
    parser.add_argument("--config",    default="config.yaml")
    parser.add_argument("--mode",      choices=["rule", "text", "vision"], default=None)
    parser.add_argument("--trinomial", default=None)
    parser.add_argument("--trinomial-file", default=None,
                        help="restrict the run to the trinomials listed in this file, one per "
                             "line (# comments and blanks ignored). Use to resume an interrupted "
                             "run, or to shard a corpus across machines. Same flag and format as "
                             "site_coder's batch_coder.py.")
    parser.add_argument("--skip-existing", metavar="DIR",
                        help="skip trinomials that already have a *.segments.json in DIR. Point "
                             "at a previous run directory to resume it into a fresh one; the two "
                             "directories then merge cleanly, since filenames are per-trinomial.")
    args = parser.parse_args()

    if args.trinomial and args.trinomial_file:
        sys.exit("[error] --trinomial and --trinomial-file are mutually exclusive.")

    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))

    input_dir    = Path(cfg["input_dir"])
    pattern      = cfg.get("trinomial_pattern", r"(\d{2}[A-Z]{2}\d+)")
    mode         = args.mode or cfg.get("mode", "vision")

    if mode == "vision" and not _check_pymupdf():
        print(_PYMUPDF_HINT.format(python=sys.executable))
        sys.exit(1)
    page_trunc   = cfg.get("page_truncation_chars", 500)
    thumb_width  = cfg.get("pdf_thumb_width", 240)
    base_url     = cfg.get("base_url")
    text_model   = cfg.get("text_model")
    vision_model = cfg.get("vision_model", "llama3.2-vision:11b")
    temperature  = cfg.get("temperature", 0.05)
    timeout      = cfg.get("timeout_seconds", 1800)
    num_ctx_min  = cfg.get("num_ctx_min", 8192)
    num_ctx_max  = cfg.get("num_ctx_max", 32768)

    seg_types_dir = Path("segment_types")

    # prompt_set: 'v1' = the prompts and behaviour of 09b6e76 (default; keeps old
    # runs reproducible). 'v2' = segment_types/v2/ prompts for pass 1 and gapfill,
    # candidate ids in gapfill, "[NO OCR TEXT]" page markers, and the deterministic
    # clean-up in lib/cleanup.py. `cleanup` can be set on its own to override.
    prompt_set = cfg.get("prompt_set", "v1")
    cleanup    = bool(cfg.get("cleanup", prompt_set != "v1"))

    runs_root = Path(cfg.get("output_dir", "runs"))
    run_dir = _make_run_dir(runs_root)
    config_path = Path(args.config)
    shutil.copy(config_path, run_dir / config_path.name)

    groups = group_by_trinomial(input_dir, pattern)
    if args.trinomial:
        t = args.trinomial.upper()
        if t not in groups:
            print(f"[error] {t} not found in {input_dir}")
            return
        groups = {t: groups[t]}
    elif args.trinomial_file:
        groups = _apply_trinomial_file(groups, Path(args.trinomial_file), input_dir)

    if args.skip_existing:
        done_dir = Path(args.skip_existing)
        if not done_dir.exists():
            sys.exit(f"[error] --skip-existing directory not found: {done_dir}")
        done = {p.name[: -len(".segments.json")].split("__")[-1]
                for p in done_dir.glob("*.segments.json")}
        before = len(groups)
        groups = {t: g for t, g in groups.items() if t not in done}
        print(f"Resume  : {len(done)} already in {done_dir.name}; "
              f"{before - len(groups)} skipped, {len(groups)} to do")
        if not groups:
            sys.exit("[done] nothing left to segment — every trinomial already has output.")

    trinomials = sorted(groups.keys())
    print(f"Run dir : {run_dir}")
    print(f"Sites   : {len(trinomials)}  {trinomials if len(trinomials) <= 20 else ''}")
    print(f"Mode    : {mode}")
    if mode == "rule":   # no model, prompts or token stats
        import rule_mode
        rule_mode.run(groups, trinomials, run_dir, _git_sha())
        print(f"\nDone.  Run directory -> {run_dir}")
        return
    if mode == "vision":
        print(f"Models  : pass1={vision_model}  passes2-4={text_model}")
    else:
        print(f"Model   : {text_model}")

    _save_prompt_snapshot(run_dir, mode, seg_types_dir, prompt_set)
    print(f"Prompts : {prompt_set}   cleanup: {cleanup}")

    ollama_cfg = {
        "text_model":    text_model,
        "vision_model":  vision_model,
        "base_url":      base_url,
        "temperature":   temperature,
        "timeout":       timeout,
        "num_ctx_min":   num_ctx_min,
        "num_ctx_max":   num_ctx_max,
        "prompt_set":    prompt_set,
        "cleanup":       cleanup,
    }

    run_started = datetime.now(timezone.utc)
    run_t0 = time.monotonic()
    site_timings: list[dict] = []
    inventory_rows: list[dict] = []
    n_processed = 0

    for trinomial in trinomials:
        entry    = groups[trinomial]
        txt_path = entry["txt"]
        pdf_path = entry.get("pdf")

        pages = parse_pages(txt_path)
        if not pages:
            print(f"  [warn] {trinomial}: no page markers in {txt_path.name}")
            continue

        site_t0 = time.monotonic()

        contact_sheet: str = ""
        effective_mode = mode
        fallback_from_vision = False
        if mode == "vision":
            if pdf_path is None:
                print(f"  [warn] {trinomial}: no PDF found — falling back to text mode for pass 1")
                effective_mode = "text"
                fallback_from_vision = True
            else:
                print(f"  [render] {trinomial}: building contact sheet ({len(pages)} pages)")
                try:
                    contact_sheet = render_pages_to_contact_sheet(pdf_path, thumb_width=thumb_width)
                except ImportError as e:
                    print(f"  [error] {e}")
                    print(f"  [warn] falling back to text mode for pass 1")
                    effective_mode = "text"
                    fallback_from_vision = True

        # Model prefix reflects the model(s) actually used for THIS trinomial,
        # not just the configured mode — a vision run that fell back to text
        # for a specific site must say so in that site's own filename.
        if effective_mode == "vision":
            prefix = f"vision__{_slug(vision_model)}__{_slug(text_model)}"
        else:
            prefix = f"text__{_slug(text_model)}"
            if fallback_from_vision:
                prefix += "__fallback-from-vision"

        segments = _segment_site_form(
            trinomial, pages, contact_sheet,
            ollama_cfg, seg_types_dir, page_trunc, effective_mode,
        )
        if not segments:
            print(f"  [warn] {trinomial}: no segments produced")
            continue

        for seg in segments:
            seg["_source_file"] = txt_path.name

        seg_file = run_dir / f"{prefix}__{trinomial}.segments.json"
        segmented_at = datetime.now().isoformat(timespec="seconds")
        seg_file.write_text(
            json.dumps({
                "trinomial":            trinomial,
                "segmented_at":         segmented_at,
                "mode":                 mode,
                "effective_mode":       effective_mode,
                "fallback_from_vision": fallback_from_vision,
                "text_model":           text_model,
                "vision_model":         vision_model if effective_mode == "vision" else None,
                "segments":             segments,
            }, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

        model_used = vision_model if effective_mode == "vision" else text_model
        append_segments_csv(run_dir, trinomial, segments, model=prefix)
        append_segmentation_map(
            run_dir, trinomial, segments,
            seg_model=model_used,
            seg_type="site_form",
        )

        site_elapsed = time.monotonic() - site_t0
        n_inv = len(segments)
        site_timings.append({
            "trinomial": trinomial,
            "seconds": round(site_elapsed, 2),
            "investigations": n_inv,
        })
        n_processed += 1

        prompt_snapshot_key = "pass1_vision" if effective_mode == "vision" else "pass1_boundaries"
        inventory_rows.append({
            "run_id":              run_dir.name,
            "tool":                "site_form_segmenter:forms",
            "model":               prefix,
            "file_name":           seg_file.name,
            "file_path":           str(seg_file),
            "source_input":        txt_path.name,
            "prompt_file":         str(_prompt_path(seg_types_dir, prompt_set,
                                       "site_form_pass1_vision.txt" if effective_mode == "vision"
                                       else "site_form_pass1_boundaries.txt")),
            "prompt_snapshot_key": prompt_snapshot_key,
            "temperature":         temperature,
            "num_ctx":             f"adaptive({num_ctx_min}-{num_ctx_max})",
            "chunk_strategy":      f"adaptive_num_ctx min={num_ctx_min} max={num_ctx_max} page_trunc_base={page_trunc}",
            "produced_at":         segmented_at,
            "output_file_path":    str(seg_file),
        })
        print(f"  [done] {trinomial} — {n_inv} investigation(s) ({site_elapsed:.1f}s)")

    run_elapsed = time.monotonic() - run_t0
    stats   = get_stats()
    total   = stats["prompt_tokens"] + stats["completion_tokens"]
    elapsed = stats["elapsed_s"]
    speed   = stats["completion_tokens"] / elapsed if elapsed > 0 else 0
    print(f"\nTokens: {total:,}  ({stats['completion_tokens']:,} generated)  Speed: {speed:.1f} tok/s")

    avg_per_site = round(run_elapsed / n_processed, 2) if n_processed else None
    (run_dir / "run_metadata.json").write_text(
        json.dumps({
            "run_id":               run_dir.name,
            "started_at":           run_started.isoformat(),
            "completed_at":         datetime.now(timezone.utc).isoformat(),
            "elapsed_seconds":      round(run_elapsed, 1),
            "mode":                 mode,
            "text_model":           text_model,
            "vision_model":         vision_model if mode == "vision" else None,
            "n_sites_processed":    n_processed,
            "avg_seconds_per_site": avg_per_site,
            "chunking": {
                "strategy":              "adaptive_num_ctx",
                "num_ctx_min":           num_ctx_min,
                "num_ctx_max":           num_ctx_max,
                "page_truncation_chars": page_trunc,
            },
            "token_stats": {
                "prompt_tokens":     stats["prompt_tokens"],
                "completion_tokens": stats["completion_tokens"],
                "total_tokens":      total,
                "tokens_per_second": round(speed, 1),
            },
            "site_timings":         site_timings,
        }, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )

    write_inventory_csv(run_dir, inventory_rows)

    print(f"\nDone.  Run directory -> {run_dir}")


# ---------------------------------------------------------------------------
# Core segmentation logic
# ---------------------------------------------------------------------------

def _segment_site_form(
    trinomial: str,
    pages: dict[int, str],
    contact_sheet: str,
    ollama_cfg: dict,
    seg_types_dir: Path,
    page_trunc: int,
    mode: str,
) -> list[dict]:
    text_model   = ollama_cfg["text_model"]
    vision_model = ollama_cfg["vision_model"]
    base_url     = ollama_cfg["base_url"]
    temp         = ollama_cfg["temperature"]
    timeout      = float(ollama_cfg["timeout"])
    num_ctx_min  = ollama_cfg.get("num_ctx_min", 8192)
    num_ctx_max  = ollama_cfg.get("num_ctx_max", 32768)
    page_trunc   = _adaptive_page_trunc(len(pages), page_trunc, num_ctx_max)
    prompt_set   = ollama_cfg.get("prompt_set", "v1")
    cleanup      = ollama_cfg.get("cleanup", False)
    marker       = 40 if prompt_set != "v1" else 0
    full_preview = build_page_preview(pages, max_chars=page_trunc, empty_marker_chars=marker)
    page_nums    = sorted(pages.keys())

    # --- Pass 1: investigation boundaries ---
    if mode == "vision" and contact_sheet:
        p1_prompt = (seg_types_dir / "site_form_pass1_vision.txt").read_text(encoding="utf-8").strip()
        investigations = extract_json_vision(
            system_prompt=p1_prompt + "\n\nReturn ONLY a JSON array. No other text.",
            user_content=(
                f"DOCUMENT: {trinomial}\n\n"
                f"The image is a contact sheet of all {len(page_nums)} pages "
                f"(p{page_nums[0]}–p{page_nums[-1]}), arranged left-to-right then "
                f"top-to-bottom. Each thumbnail is labeled with its page number in red.\n\n"
                "Identify each distinct site investigation (site form) in this document."
            ),
            images=[contact_sheet],
            model=vision_model,
            base_url=base_url, temperature=temp, timeout=timeout,
            label=f"seg-p1-vision:{trinomial}",
        )
    else:
        p1_prompt = _prompt_path(seg_types_dir, prompt_set, "site_form_pass1_boundaries.txt").read_text(encoding="utf-8").strip()
        p1_system = p1_prompt + "\n\nReturn ONLY a JSON array. No other text."
        p1_user   = f"DOCUMENT: {trinomial}\n\n{full_preview}"
        investigations = extract_json(
            system_prompt=p1_system,
            user_content=p1_user,
            model=text_model,
            base_url=base_url, temperature=temp, timeout=timeout,
            label=f"seg-p1:{trinomial}",
            num_ctx=_estimate_num_ctx(p1_system, p1_user, min_ctx=num_ctx_min, max_ctx=num_ctx_max),
        )

    if not isinstance(investigations, list) or not investigations:
        print(f"    [warn] pass1 failed for {trinomial} — single segment fallback")
        investigations = [{"label": trinomial, "year": None, "pages": sorted(pages.keys())}]

    investigations = _fill_coverage_gaps(
        trinomial, investigations, pages, ollama_cfg, seg_types_dir, page_trunc,
    )
    if cleanup:
        for n in resolve_overlaps(investigations):
            print(f"    [cleanup] {trinomial}: {n}")

    segments = []
    for inv in investigations:
        label     = inv.get("label", trinomial)
        year      = inv.get("year")
        inv_pages = sorted(int(p) for p in inv.get("pages", []) if int(p) in pages)
        if not inv_pages:
            continue

        inv_preview = build_page_preview(
            {p: pages[p] for p in inv_pages}, max_chars=page_trunc, empty_marker_chars=marker
        )
        inv_context = f"INVESTIGATION: {label}\nPAGES: {inv_pages}\n\n{inv_preview}"

        # --- Pass 2: site record form page ---
        p2_prompt = _prompt_path(seg_types_dir, prompt_set, "site_form_pass2_form_page.txt").read_text(encoding="utf-8").strip()
        p2_system = p2_prompt + "\n\nReturn ONLY a JSON object. No other text."
        r2 = extract_json(
            system_prompt=p2_system,
            user_content=inv_context,
            model=text_model, base_url=base_url,
            temperature=temp, timeout=timeout,
            label=f"seg-p2:{trinomial}:{label}",
            num_ctx=_estimate_num_ctx(p2_system, inv_context, min_ctx=num_ctx_min, max_ctx=num_ctx_max),
        )
        form_pages = _page_list(r2, "form_pages", inv_pages)

        # --- Pass 3: narrative pages ---
        p3_template = _prompt_path(seg_types_dir, prompt_set, "site_form_pass3_narrative.txt").read_text(encoding="utf-8")
        p3_system   = (p3_template.replace("{form_pages}", str(form_pages)).strip()
                        + "\n\nReturn ONLY a JSON object. No other text.")
        r3 = extract_json(
            system_prompt=p3_system,
            user_content=inv_context,
            model=text_model, base_url=base_url,
            temperature=temp, timeout=timeout,
            label=f"seg-p3:{trinomial}:{label}",
            num_ctx=_estimate_num_ctx(p3_system, inv_context, min_ctx=num_ctx_min, max_ctx=num_ctx_max),
        )
        narrative_pages = _page_list(r3, "narrative_pages", inv_pages)

        # --- Pass 4: NRHP eligibility pages ---
        p4_prompt = _prompt_path(seg_types_dir, prompt_set, "site_form_pass4_nrhp.txt").read_text(encoding="utf-8").strip()
        p4_system = p4_prompt + "\n\nReturn ONLY a JSON object. No other text."
        r4 = extract_json(
            system_prompt=p4_system,
            user_content=inv_context,
            model=text_model, base_url=base_url,
            temperature=temp, timeout=timeout,
            label=f"seg-p4:{trinomial}:{label}",
            num_ctx=_estimate_num_ctx(p4_system, inv_context, min_ctx=num_ctx_min, max_ctx=num_ctx_max),
        )
        nrhp_pages = _page_list(r4, "nrhp_pages", [])

        segments.append({
            "label":           label,
            "year":            year,
            "pages":           inv_pages,
            "form_pages":      form_pages,
            "narrative_pages": narrative_pages,
            "nrhp_pages":      nrhp_pages,
        })

    if cleanup:
        for n in merge_formless(segments):
            print(f"    [cleanup] {trinomial}: {n}")

    return segments


def _prompt_path(seg_types_dir: Path, prompt_set: str, name: str) -> Path:
    """segment_types/<prompt_set>/<name> if it exists, else segment_types/<name>.
    prompt_set 'v1' always means the base directory."""
    if prompt_set and prompt_set != "v1":
        p = seg_types_dir / prompt_set / name
        if p.exists():
            return p
    return seg_types_dir / name


def _estimate_num_ctx(
    *texts: str,
    min_ctx: int = 8192,
    max_ctx: int = 32768,
    completion_budget: int = 1024,
    chars_per_token: int = 3,
) -> int:
    """Estimate a num_ctx large enough to hold `texts` plus headroom for the
    model's response, clamped to [min_ctx, max_ctx] and rounded up to the
    nearest 1024.

    Ollama defaults num_ctx to 2048 regardless of the model's native context
    length, which silently truncates long prompts and produces garbled JSON.
    """
    total_chars = sum(len(t) for t in texts)
    est_tokens  = total_chars // chars_per_token + completion_budget
    ctx = ((est_tokens + 1023) // 1024) * 1024
    return max(min_ctx, min(max_ctx, ctx))


def _adaptive_page_trunc(
    num_pages: int,
    base_trunc: int,
    max_ctx: int,
    chars_per_token: int = 3,
    completion_budget: int = 1024,
    overhead_chars: int = 1000,
    floor: int = 500,
) -> int:
    """Reduce per-page truncation for documents with many pages so the full
    preview still fits within max_ctx, without chunking. Falls back to
    `base_trunc` for documents small enough to fit as-is.
    """
    if num_pages <= 0:
        return base_trunc
    budget_chars = (max_ctx - completion_budget) * chars_per_token - overhead_chars
    max_per_page = budget_chars // num_pages
    return max(floor, min(base_trunc, max_per_page))


def _contiguous_runs(nums: list[int]) -> list[list[int]]:
    """Group a sorted list of ints into maximal contiguous runs."""
    runs: list[list[int]] = []
    for n in nums:
        if runs and n == runs[-1][-1] + 1:
            runs[-1].append(n)
        else:
            runs.append([n])
    return runs


def _fill_coverage_gaps(
    trinomial: str,
    investigations: list[dict],
    pages: dict[int, str],
    ollama_cfg: dict,
    seg_types_dir: Path,
    page_trunc: int,
    pad: int = 2,
) -> list[dict]:
    """Ensure every page in `pages` is claimed by some investigation.

    Pass 1 sometimes drops pages (often page 0, or whole multi-page runs)
    entirely from every segment's `pages` array. For each maximal run of
    unassigned pages, run a second prompt over that run plus `pad` pages of
    surrounding context, asking the model to assign the missing pages to an
    existing adjacent investigation or to a new one. Anything still
    unassigned afterwards is snapped to the nearest investigation by page
    distance, so coverage is guaranteed.
    """
    all_pages = set(pages.keys())
    v2        = ollama_cfg.get("prompt_set", "v1") != "v1"
    cleanup   = ollama_cfg.get("cleanup", False)
    prompt_set = ollama_cfg.get("prompt_set", "v1")
    marker    = 40 if v2 else 0

    for inv in investigations:
        inv["pages"] = sorted(int(p) for p in inv.get("pages", []) if int(p) in all_pages)

    assigned = {p for inv in investigations for p in inv["pages"]}
    missing  = sorted(all_pages - assigned)
    if not missing:
        if cleanup:   # v1 returns here unsorted, leaving seg order = model order
            investigations.sort(key=lambda inv: min(inv["pages"]) if inv["pages"] else 0)
        return investigations

    text_model  = ollama_cfg["text_model"]
    base_url    = ollama_cfg["base_url"]
    temp        = ollama_cfg["temperature"]
    timeout     = float(ollama_cfg["timeout"])
    num_ctx_min = ollama_cfg.get("num_ctx_min", 8192)
    num_ctx_max = ollama_cfg.get("num_ctx_max", 32768)

    gapfill_file = _prompt_path(seg_types_dir, prompt_set, "site_form_pass1_gapfill.txt")
    if not gapfill_file.exists():
        gapfill_template = None
    else:
        gapfill_template = gapfill_file.read_text(encoding="utf-8").strip()

    lo_bound, hi_bound = min(all_pages), max(all_pages)

    for run in _contiguous_runs(missing):
        if gapfill_template is None:
            break

        lo = max(lo_bound, run[0] - pad)
        hi = min(hi_bound, run[-1] + pad)
        window_pages = [p for p in range(lo, hi + 1) if p in all_pages]

        if v2:   # ids let the model attach pages without reproducing a label string
            candidates = [
                {"id": k, "label": inv["label"], "year": inv.get("year")}
                for k, inv in enumerate(investigations)
                if inv["pages"] and set(inv["pages"]) & set(window_pages)
            ]
        else:
            candidates = [
                {"label": inv["label"], "year": inv.get("year")}
                for inv in investigations
                if inv["pages"] and set(inv["pages"]) & set(window_pages)
            ]

        preview = build_page_preview({p: pages[p] for p in window_pages}, max_chars=page_trunc,
                                     empty_marker_chars=marker)
        gf_system = (
            gapfill_template
            .replace("{MISSING_PAGES}", str(run))
            .replace("{CANDIDATES}", json.dumps(candidates, ensure_ascii=False))
            + "\n\nReturn ONLY a JSON array. No other text."
        )
        gf_user = f"DOCUMENT: {trinomial}\n\n{preview}"
        result = extract_json(
            system_prompt=gf_system,
            user_content=gf_user,
            model=text_model, base_url=base_url,
            temperature=temp, timeout=timeout,
            label=f"seg-p1-gapfill:{trinomial}:{run[0]}-{run[-1]}",
            num_ctx=_estimate_num_ctx(gf_system, gf_user, min_ctx=num_ctx_min, max_ctx=num_ctx_max),
        )

        if not isinstance(result, list):
            print(f"    [warn] {trinomial}: gapfill failed for pages {run}")
            continue

        missing_set = set(run)
        for group in result:
            if not isinstance(group, dict):
                continue
            label     = group.get("label")
            new_pages = sorted(int(p) for p in group.get("pages", []) if str(p).lstrip("-").isdigit() and int(p) in missing_set)
            if v2 and new_pages:
                # attach_to wins; a "new" group is believed only if its first page
                # opens like a site record form, else it joins the preceding investigation.
                aid = group.get("attach_to")
                target = (investigations[aid] if isinstance(aid, int) and not isinstance(aid, bool)
                          and 0 <= aid < len(investigations) else None)
                if target is None and label:
                    target = next((inv for inv in investigations if inv["label"] == label), None)
                if target is None and not starts_with_site_record(pages[new_pages[0]]):
                    target = preceding_investigation(investigations, new_pages[0])
                    print(f"    [cleanup] {trinomial}: gapfill proposed new '{label}' for pages "
                          f"{new_pages} without a site record header; attached to '{target['label'] if target else None}'")
                if target is not None:
                    target["pages"] = sorted(set(target["pages"]) | set(new_pages))
                    continue
                if not label:
                    label = f"{group.get('year') or 'undated'} Investigation"
            if not label or not new_pages:
                continue
            existing = next((inv for inv in investigations if inv["label"] == label), None)
            if existing is not None:
                existing["pages"] = sorted(set(existing["pages"]) | set(new_pages))
            else:
                investigations.append({
                    "label": label,
                    "year":  group.get("year"),
                    "pages": new_pages,
                })

    # Deterministic fallback: snap any still-unassigned page to the
    # nearest investigation by page distance.
    assigned = {p for inv in investigations for p in inv["pages"]}
    still_missing = sorted(all_pages - assigned)
    if still_missing:
        print(f"    [warn] {trinomial}: pages {still_missing} unassigned after gapfill — snapping to nearest segment")
        for p in still_missing:
            candidates = [inv for inv in investigations if inv["pages"]]
            if not candidates:
                continue
            if cleanup:   # ties go to the PRECEDING investigation, not the first in list order
                nearest = min(candidates, key=lambda inv: (
                    min(abs(p - q) for q in inv["pages"]),
                    0 if min(inv["pages"]) <= p else 1))
            else:
                nearest = min(candidates, key=lambda inv: min(abs(p - q) for q in inv["pages"]))
            nearest["pages"] = sorted(set(nearest["pages"]) | {p})

    investigations.sort(key=lambda inv: min(inv["pages"]) if inv["pages"] else 0)
    return investigations


def _page_list(result, key: str, valid_pages: list[int]) -> list[int]:
    if not isinstance(result, dict):
        return []
    raw = result.get(key, [])
    if not isinstance(raw, list):
        return []
    pages = [int(p) for p in raw if str(p).lstrip("-").isdigit()]
    if valid_pages:
        pages = [p for p in pages if p in valid_pages]
    return sorted(pages)


def _save_prompt_snapshot(out_dir: Path, mode: str, seg_types_dir: Path, prompt_set: str = "v1") -> None:
    p1_file = "site_form_pass1_vision.txt" if mode == "vision" else "site_form_pass1_boundaries.txt"
    p1_key  = "pass1_vision"               if mode == "vision" else "pass1_boundaries"
    files = [
        (p1_key,           p1_file),
        ("pass1_gapfill",  "site_form_pass1_gapfill.txt"),
        ("pass2_form_page", "site_form_pass2_form_page.txt"),
        ("pass3_narrative", "site_form_pass3_narrative.txt"),
        ("pass4_nrhp",      "site_form_pass4_nrhp.txt"),
    ]
    prompts = {
        name: _prompt_path(seg_types_dir, prompt_set, fname).read_text(encoding="utf-8")
        for name, fname in files
        if _prompt_path(seg_types_dir, prompt_set, fname).exists()
    }
    (out_dir / "prompts.yaml").write_text(
        yaml.dump({"segmentation_prompts": prompts},
                  allow_unicode=True, default_flow_style=False, sort_keys=False),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
