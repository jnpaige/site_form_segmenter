"""Parse text_docling.txt into page-indexed dicts.

text_docling.txt uses '=== Page N ===' as page boundary markers.
"""
import re
from pathlib import Path

_PAGE_HEADER = re.compile(r'^=== Page (\d+) ===$', re.MULTILINE)


def parse_pages(txt_path: Path) -> dict[int, str]:
    """Split text_docling.txt on === Page N === markers.

    Returns {page_num: page_text} with whitespace stripped per page.
    Returns empty dict if no page markers found.
    """
    text = txt_path.read_text(encoding="utf-8", errors="ignore")
    splits = list(_PAGE_HEADER.finditer(text))
    if not splits:
        return {}

    pages = {}
    for i, match in enumerate(splits):
        page_num = int(match.group(1))
        start = match.end()
        end = splits[i + 1].start() if i + 1 < len(splits) else len(text)
        pages[page_num] = text[start:end].strip()

    return pages


def build_page_preview(pages: dict[int, str], max_chars: int = 500,
                       empty_marker_chars: int = 0) -> str:
    """Build a truncated multi-page view for the segmentation prompt.

    empty_marker_chars > 0 (prompt_set v2): a page with fewer than that many
    characters gets a "[NO OCR TEXT]" line, so maps and photographs are visible
    to the model as pages instead of vanishing as blank text.
    """
    parts = []
    for page_num in sorted(pages):
        content = pages[page_num]
        if empty_marker_chars and len(content.strip()) < empty_marker_chars:
            body = f"{content}\n[NO OCR TEXT]" if content else "[NO OCR TEXT]"
            parts.append(f"=== Page {page_num} ===\n{body}")
            continue
        preview = content[:max_chars]
        if len(content) > max_chars:
            preview += "\n[... truncated]"
        parts.append(f"=== Page {page_num} ===\n{preview}")
    return "\n\n".join(parts)
