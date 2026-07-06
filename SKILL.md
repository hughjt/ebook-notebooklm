---
name: ebook-notebooklm
description: Split an ebook/PDF into chapters, upload them as separate sources into a single NotebookLM notebook, then submit per-chapter Audio Overviews. Use when the user wants per-chapter audio overviews from an ebook or long PDF rather than processing the whole document at once.
---

# eBook NotebookLM Pipeline

## Overview

This skill automates turning a multi-chapter ebook/PDF into per-chapter NotebookLM Audio Overviews. It covers concerns the base `notebooklm-studio` skill does not:

1. **PDF chapter extraction** - split by bookmarks, page ranges, or keyword anchors.
2. **Single notebook, all chapters** - upload all chapter PDFs as separate sources into one notebook.
3. **Per-chapter generation** - each Audio Overview uses `--source CHAPTER_SOURCE_ID` to limit generation to exactly one chapter's source, submitted concurrently with `--no-wait` so all chapters generate in parallel.
4. **No downloads** - artifacts stay in NotebookLM; Codex tracks artifact IDs and titles.

## Prerequisites

- `notebooklm-py` CLI installed, authenticated, and validated (`notebooklm auth check --test --json`).
- `pymupdf` Python package for PDF splitting.
- Verify available `--language` codes before generating: `notebooklm language list` (use `zh_Hans` for Simplified Chinese, `en` for English, etc.).

## Workflow

### Step 1: Split the PDF into chapters

Use the bundled script to extract chapters:

```bash
python scripts/split_pdf_chapters.py \
  /path/to/book.pdf \
  --out-dir ./pdf_chapters \
  --prefix ch \
  --by-bookmarks \
  --print-manifest
```

The script supports three split modes:

| Mode | Flag | When to use |
|------|------|-------------|
| Bookmarks | `--by-bookmarks` | PDF has TOC entries (most academic/professional PDFs) |
| Page ranges | `--by-pages 1 15 30` | PDF has no TOC; you know where chapters start |
| Keywords | `--by-keywords "^Chapter \d+" "^第.+章"` | PDF has no TOC but chapter headings follow a pattern |
| Auto | (default) | Try bookmarks; fall back to whole-PDF single chapter |

Bookmark-specific options:

- `--min-level 1 --max-level 2` - split on top-level and second-level TOC entries.
- `--toc-filter "Introduction" "Method"` - only use matching TOC entries as split points.

The script writes a `chapter_manifest.json` in the output directory with every chapter's file path, page range, and label. Pass `--manifest /path/to/custom.json` to override.

**Merge thin frontmatter**: If the first few TOC entries are thin (cover, foreword, preface, intro, ~1-5 pages each), merge them into a single preamble PDF using pymupdf, then treat that as chapter 000.

### Step 2: Create one notebook and upload all chapter PDFs

Create a single notebook for the whole book:

```bash
notebooklm create "{BookTitle} (chapter-by-chapter)" --use --json
```

**Every `source add` returns a source ID - collect them all in a mapping** (`label -> source_id`), because Step 3 requires `--source SOURCE_ID` for per-chapter generation:

```bash
notebooklm source add ./pdf_chapters/ch_000_Preface.pdf --json
notebooklm source add ./pdf_chapters/ch_001_Introduction.pdf --json
# ... repeat for every chapter
```

After uploading all sources, verify they are all `"status": "ready"` before generating:

```bash
notebooklm source list --json
```

### Step 3: Submit all Audio Overviews concurrently

For each chapter, submit one `generate audio` command with `--no-wait` and the chapter's source ID. Use `-s SOURCE_ID` to limit the generation to exactly that chapter's PDF, ensuring no cross-contamination from other chapters:

```bash
notebooklm generate audio "Discuss chapter '{ChapterLabel}' in depth" \
  --format deep-dive \
  --language zh_Hans \
  -s CHAPTER_SOURCE_ID \
  --no-wait \
  --json
```

**Order of operations**:

1. For each chapter, submit the `generate audio --no-wait` command - do NOT wait for one to finish before submitting the next.
2. Collect the `task_id` and `source_id` for each submission.
3. After all submissions, poll every task for completion:

```bash
notebooklm artifact wait TASK_ID --timeout 1200 --interval 15 --json
```

This lets all chapters generate in parallel on NotebookLM's side, dramatically reducing total wall-clock time.

### Chapter PDF Naming Convention

| Artifact | Pattern |
|----------|---------|
| Chapter PDF | `{prefix}_{NNN}_{Label}.pdf` |
| Chapter manifest | `chapter_manifest.json` |

Where `{NN}` is zero-padded chapter index and `{Label}` is a sanitised chapter title.

## Tracking Artifacts

After all generations complete, build an artifact tracker in the same output directory (`chapter_artifact_manifest.json`):

```json
{
  "source_pdf": "...",
  "notebook_id": "5d2c8f89-...",
  "notebook_title": "BookTitle (chapter-by-chapter)",
  "total_chapters": 7,
  "chapters": [
    {
      "index": 0,
      "label": "Preface",
      "audio_task_id": "3d79c3ae-...",
      "audio_title": "Generated title from NotebookLM",
      "audio_status": "completed",
      "video_task_id": null
    }
  ]
}
```

Do not download audio files unless the user explicitly asks. The default deliverable is the artifact tracker JSON.

## Error Handling

- **Source ingestion fails**: The chapter PDF may be too large (>200 MB) or contain unsupported elements. Re-extract the chapter with explicit page ranges and retry.
- **Generation times out**: The `generate --no-wait` command itself should return quickly. Use `artifact wait TASK_ID --timeout 1200 --interval 15` for polling. Audio Overviews on long chapters can take 10+ minutes.
- **NotebookLM may reject concurrent submissions**: If a `generate --no-wait` call returns a rate-limit error, wait 30 seconds and retry that specific chapter.
- **NotebookLM quota exceeded**: Spread generation across multiple sessions. Wait for quota reset (usually 24h).
- **CLI command errors**: Verify notebooklm-py is up to date. Run `notebooklm doctor --json` before escalating.
- **A chapter fails mid-pipeline**: Do NOT restart from scratch. Use `notebooklm artifact list --type audio --json` to check which tasks completed, then resume only the failed ones.

## Dependencies

This skill composes with `notebooklm-studio`. It delegates to that skill's scripts and CLI references for all NotebookLM operations. The `split_pdf_chapters.py` script is bundled with this skill.
