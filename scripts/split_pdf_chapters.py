#!/usr/bin/env python3
"""Split a PDF into chapter files and output a chapter manifest.

Supports three splitting strategies:
  --by-bookmarks   Use PDF table-of-contents (TOC) entries as split points.
  --by-pages       Split at specific page numbers.
  --by-keywords    Find pages containing regex patterns and split before them.

Outputs:
  - Chapter PDFs named with a configurable prefix + chapter index.
  - A JSON manifest listing each chapter's file path, page range, and label.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    import pymupdf
except ImportError:
    pymupdf = None


def _get_doc(path: str | Path):
    if pymupdf is None:
        raise RuntimeError("PyMuPDF (pymupdf) is required. Install with: pip install pymupdf")
    return pymupdf.open(str(path))


def _sanitize_label(label: str) -> str:
    """Turn a TOC entry or keyword into a safe filename segment."""
    safe = re.sub(r"[^\w\-\u4e00-\u9fff]+", "_", label).strip("_")
    return safe if safe else "chapter"


def split_by_bookmarks(
    pdf_path: Path,
    out_dir: Path,
    prefix: str = "chapter",
    min_level: int = 1,
    max_level: int = 1,
    toc_filter: list[str] | None = None,
) -> list[dict]:
    """Split PDF using its table-of-contents/bookmark structure.

    Args:
        pdf_path: Input PDF path.
        out_dir: Output directory for chapter PDFs.
        prefix: Filename prefix for chapter PDFs.
        min_level: Minimum TOC depth level to split on.
        max_level: Maximum TOC depth level to split on.
        toc_filter: If given, only split on TOC entries whose text contains
                    any of these substrings (case-insensitive).

    Returns:
        List of chapter dicts with keys: index, label, filename, start_page,
        end_page, page_count.
    """
    doc = _get_doc(pdf_path)
    toc = doc.get_toc()
    if not toc:
        doc.close()
        raise ValueError("PDF has no table of contents. Use --by-pages or --by-keywords instead.")

    # Filter TOC entries by level and optional label filter
    split_entries = [
        e for e in toc
        if min_level <= e[0] <= max_level
        and (not toc_filter or any(f.lower() in e[1].lower() for f in toc_filter))
    ]
    if not split_entries:
        doc.close()
        raise ValueError(
            f"No TOC entries found at level(s) {min_level}-{max_level}"
            + (f" matching filter {toc_filter}" if toc_filter else "")
        )

    total_pages = len(doc)
    chapters: list[dict] = []

    for i, entry in enumerate(split_entries):
        level, label, toc_page = entry  # toc_page is 1-based
        # The TOC page is the first page of the chapter. We use zero-based index.
        start = toc_page - 1
        # End is the page before the next split entry, or the last page of the doc.
        if i + 1 < len(split_entries):
            end = split_entries[i + 1][2] - 2  # next chapter's first page minus 1
        else:
            end = total_pages - 1

        if end < start:
            end = start  # Single-page chapter

        safe_label = _sanitize_label(label) if label else f"{prefix}_{i+1:03d}"
        filename = f"{prefix}_{i+1:03d}_{safe_label}.pdf"
        out_path = out_dir / filename

        # Extract pages
        new_doc = pymupdf.open()
        new_doc.insert_pdf(doc, from_page=start, to_page=end)
        new_doc.save(str(out_path))
        new_doc.close()

        chapters.append({
            "index": i + 1,
            "label": label or f"Chapter {i+1}",
            "filename": filename,
            "filepath": str(out_path.resolve()),
            "start_page": start + 1,  # 1-based for user display
            "end_page": end + 1,
            "page_count": end - start + 1,
        })

    doc.close()
    return chapters


def split_by_pages(
    pdf_path: Path,
    out_dir: Path,
    split_pages: list[int],
    prefix: str = "chapter",
    labels: list[str] | None = None,
) -> list[dict]:
    """Split PDF at specific page boundaries.

    Args:
        pdf_path: Input PDF path.
        out_dir: Output directory.
        split_pages: 1-based page numbers where new chapters begin.
        prefix: Filename prefix.
        labels: Optional labels for each chapter (len must match splits).

    Returns:
        List of chapter dicts.
    """
    doc = _get_doc(pdf_path)
    total = len(doc)

    # Normalise: ensure page 1 is always a split point and deduplicate
    pages = sorted(set(split_pages))
    if pages and pages[0] != 1:
        pages.insert(0, 1)
    elif not pages:
        pages = [1]

    chapters: list[dict] = []
    for i, start in enumerate(pages):
        start_0 = start - 1
        if start_0 >= total:
            break
        end_0 = (pages[i + 1] - 2) if i + 1 < len(pages) else total - 1
        if end_0 < start_0:
            end_0 = start_0

        label = labels[i] if labels and i < len(labels) else f"Chapter_{i+1}"
        safe_label = _sanitize_label(label)
        filename = f"{prefix}_{i+1:03d}_{safe_label}.pdf"
        out_path = out_dir / filename

        new_doc = pymupdf.open()
        new_doc.insert_pdf(doc, from_page=start_0, to_page=end_0)
        new_doc.save(str(out_path))
        new_doc.close()

        chapters.append({
            "index": i + 1,
            "label": label,
            "filename": filename,
            "filepath": str(out_path.resolve()),
            "start_page": start_0 + 1,
            "end_page": end_0 + 1,
            "page_count": end_0 - start_0 + 1,
        })

    doc.close()
    return chapters


def split_by_keywords(
    pdf_path: Path,
    out_dir: Path,
    patterns: list[str],
    prefix: str = "chapter",
    labels: list[str] | None = None,
) -> list[dict]:
    """Split PDF by finding pages where keyword/regex patterns appear.

    For each pattern, the first page on which it appears marks the start
    of that chapter. Chapters use text from ALL pages, not just the page
    containing the keyword.

    Args:
        pdf_path: Input PDF path.
        out_dir: Output directory.
        patterns: Regex patterns (or plain-text keywords) to find split points.
        prefix: Filename prefix.
        labels: Optional chapter labels (len must match patterns).

    Returns:
        List of chapter dicts.
    """
    doc = _get_doc(pdf_path)
    total = len(doc)

    # Find the first matching page for each pattern (1-based)
    split_pages: list[int] = []
    used_labels: list[str] = []
    for i, pattern in enumerate(patterns):
        compiled = re.compile(pattern, re.IGNORECASE)
        found_page = None
        for page_num in range(total):
            text = doc[page_num].get_text()
            if compiled.search(text):
                found_page = page_num + 1  # 1-based
                break
        if found_page is not None:
            split_pages.append(found_page)
            used_labels.append(labels[i] if labels and i < len(labels) else pattern)
        else:
            print(
                f"[warn] Pattern {pattern!r} not found in any page; skipping.",
                file=sys.stderr,
            )

    if not split_pages:
        doc.close()
        raise ValueError("None of the keyword patterns matched any page in the PDF.")

    doc.close()
    return split_by_pages(pdf_path, out_dir, split_pages, prefix, used_labels)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Split a PDF into chapters and output a JSON manifest."
    )
    parser.add_argument("pdf", type=Path, help="Input PDF file path")
    parser.add_argument(
        "--out-dir", "-o",
        type=Path,
        default=Path.cwd(),
        help="Output directory for chapter PDFs (default: current dir)",
    )
    parser.add_argument(
        "--prefix", default="chapter",
        help="Filename prefix for chapter PDFs (default: 'chapter')",
    )

    # Split mode
    mode = parser.add_argument_group("split mode (choose one)")
    mode.add_argument(
        "--by-bookmarks", action="store_true",
        help="Split using PDF table-of-contents bookmarks",
    )
    mode.add_argument(
        "--by-pages", type=int, nargs="+",
        help="Split at 1-based page number(s), e.g. --by-pages 1 25 50",
    )
    mode.add_argument(
        "--by-keywords", type=str, nargs="+",
        help="Split before pages containing these regex patterns, e.g. "
             "--by-keywords '^Chapter 1' '^Chapter 2'",
    )

    # Bookmark-specific options
    bm = parser.add_argument_group("bookmark options")
    bm.add_argument(
        "--min-level", type=int, default=1,
        help="Minimum TOC depth level for bookmark split (default: 1)",
    )
    bm.add_argument(
        "--max-level", type=int, default=1,
        help="Maximum TOC depth level for bookmark split (default: 1)",
    )
    bm.add_argument(
        "--toc-filter", type=str, nargs="+",
        help="Only split on TOC entries containing these substrings",
    )

    # Labels
    parser.add_argument(
        "--labels", type=str, nargs="+",
        help="Chapter labels (must match number of chapters)",
    )

    # Output options
    parser.add_argument(
        "--manifest", type=Path,
        help="Write chapter manifest JSON to this path (default: <out-dir>/chapter_manifest.json)",
    )
    parser.add_argument(
        "--print-manifest", action="store_true",
        help="Print chapter manifest to stdout",
    )

    args = parser.parse_args()

    if not args.pdf.exists():
        print(f"Error: PDF not found: {args.pdf}", file=sys.stderr)
        return 1

    args.out_dir.mkdir(parents=True, exist_ok=True)

    try:
        if args.by_bookmarks:
            chapters = split_by_bookmarks(
                args.pdf, args.out_dir, args.prefix,
                args.min_level, args.max_level, args.toc_filter,
            )
        elif args.by_pages:
            chapters = split_by_pages(
                args.pdf, args.out_dir, args.by_pages, args.prefix, args.labels,
            )
        elif args.by_keywords:
            chapters = split_by_keywords(
                args.pdf, args.out_dir, args.by_keywords, args.prefix, args.labels,
            )
        else:
            # Default: try bookmarks first, fall back to single-chapter
            try:
                chapters = split_by_bookmarks(
                    args.pdf, args.out_dir, args.prefix,
                    args.min_level, args.max_level, args.toc_filter,
                )
            except ValueError:
                # No bookmarks → treat the whole PDF as one chapter
                safe_name = _sanitize_label(args.pdf.stem)
                filename = f"{args.prefix}_001_{safe_name}.pdf"
                out_path = args.out_dir / filename
                doc = _get_doc(args.pdf)
                total = len(doc)
                new_doc = pymupdf.open()
                new_doc.insert_pdf(doc, from_page=0, to_page=total - 1)
                new_doc.save(str(out_path))
                new_doc.close()
                doc.close()
                chapters = [{
                    "index": 1,
                    "label": args.pdf.stem,
                    "filename": filename,
                    "filepath": str(out_path.resolve()),
                    "start_page": 1,
                    "end_page": total,
                    "page_count": total,
                }]

    except (ValueError, RuntimeError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    manifest = {
        "source_pdf": str(args.pdf.resolve()),
        "output_dir": str(args.out_dir.resolve()),
        "split_mode": "bookmarks" if args.by_bookmarks else (
            "pages" if args.by_pages else (
                "keywords" if args.by_keywords else "auto"
            )
        ),
        "chapter_count": len(chapters),
        "chapters": chapters,
    }

    manifest_path = args.manifest or (args.out_dir / "chapter_manifest.json")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    if args.print_manifest:
        print(json.dumps(manifest, indent=2, ensure_ascii=False))

    print(f"Split {args.pdf.name} into {len(chapters)} chapter(s).")
    print(f"Manifest: {manifest_path.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
