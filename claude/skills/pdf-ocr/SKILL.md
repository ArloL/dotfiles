---
name: pdf-ocr
description: Use when turning PDFs into clean Markdown or text — scanned papers, image-only pages, multi-column layouts — or when text already extracted from a PDF is garbled, e.g. spliced columns, scrambled tables, broken ligatures ("speci® c"), (cid:123) codes, words hyphenated across lines, download watermarks, misread words or digits.
---

# PDF OCR

Text layers are often garbled and OCR gets reading order wrong, so take the best machine reading of each page, then have a vision model check it against the page image.

Needs macOS 26+ with Swift, `uv` and `pdftotext` (`brew install poppler`). English only: `/usr/share/dict/words` decides what counts as garbled, and `vocr.swift` is set to `en-US`.

## Setup

```bash
K=~/.claude/skills/pdf-ocr/scripts
export OCR_WORK=<dir>   # one per project, outside git, durable if the work spans days
```

Shell state doesn't persist between tool calls: set both each time. Keep `file.md` beside `file.pdf` under the same name, and names unique within a project: work files are keyed by them.

## 1. Extract the text layer

For each page, keeps the cleanest of pypdf, pdfminer, pdftotext and PyMuPDF; undoes ligatures, hyphenation and watermarks.

```bash
uv run --quiet --with pypdf,pdfminer.six,pymupdf \
  python -I $K/best.py file.pdf > file.md
python3 -I $K/ligatures.py --fix *.md   # "Offi ce", "speci® c", "/five.prop"
python3 -I $K/garble.py *.md            # share of non-words
```

A high garble score (over 7%) means trouble; a low one proves nothing, because it can't see reading order, scrambled tables or wrong digits. Read some pages of each file, then choose per file:

| Text layer | Next |
|---|---|
| missing or unreadable (image-only pages, bad scans) | step 2 |
| reads in the right order, scanned or not | step 3 |

Don't run `build.py` on a scan whose text layer reads well: it may accept worse text.

Keep the `<!-- PDF page N (…) -->` markers until the end: every later script finds pages by them. Front matter is fine.

## 2. Replace unreadable pages with OCR

macOS Vision at five resolutions plus line recognition, then the majority reading of each word.

```bash
bash $K/ocr.sh file.pdf          # or only some: ocr.sh file.pdf 8 20 21
python3 -I $K/build.py file.md scan
```

`build.py` writes `$OCR_WORK/final/file.md`. If it reads better than `file.md`, back that up (the text layer is a useful independent check later) and copy the new one over it. Spliced columns are expected; the agents below re-transcribe those pages. For a mostly digital PDF use `imagepages` instead of `scan`: it replaces only pages whose text layer is nearly empty.

Then check the suspects: words the runs disagreed on or the dictionary lacks. Make jobs of 8–12 pages, with any name:

```bash
python3 -I $K/mkjob.py file.md <job> <first> <last>
```

After applying those, `mkpages.py proofread file.md` covers the pages that weren't re-transcribed, word by word.

## 3. Check readable text layers

First against Vision, an independent reading that also catches wrong digits ("158" for "15°") and text that exists only in figures. It costs no tokens, so run it on every file:

```bash
bash $K/ocr.sh file.pdf                   # each PDF
python3 -I $K/crosscheck.py *.md          # lists suspects and pages missing text
python3 -I $K/mkjob.py file.md <job> <first> <last>
```

Vision can't judge reading order. In a short document, read every page yourself; in a long one, let agents triage:

```bash
python3 -I $K/triage.py legibility *.md   # scrambled, garbled, missing text
python3 -I $K/triage.py typos *.md        # misreads, split or joined words
python3 -I $K/nonwords.py *.md
```

Then fix what was found, either from the flag files or by page number:

```bash
python3 -I $K/mkpages.py retranscribe \
  $OCR_WORK/triage/crosscheck.json $OCR_WORK/triage/legibility/*.json
python3 -I $K/mkpages.py proofread \
  $OCR_WORK/triage/typos/*.json $OCR_WORK/triage/nonwords.json
python3 -I $K/mkpages.py retranscribe file.md 1 2 3
```

Apply re-transcriptions before making proofreading or suspect jobs: pages done once are then skipped. Re-transcribe pages with tables or figures that matter. Grep for garbled dashes too ("49 ± 85", "¾").

## Running the agents

Each script prints the `.prompt` files it wrote. Give each to a subagent ("Follow the instructions in <file>"): Sonnet for triage, Opus for everything that reads page images. They can run in parallel, since each writes only its own output file. Then apply the jobs one at a time:

```bash
python3 -I $K/apply.py file.md \
  $OCR_WORK/jobs/<job>.json $OCR_WORK/fixes/<job>.json
```

It edits `file.md` in place; check its `missed` count.

## Finish

What the files should look like depends on their use; ask if it isn't clear. For a source archive, keep the page markers. For a document to read or work from, do this last, since no script works without the markers:

- remove markers, running heads and page numbers;
- join sentences and tables split across pages, and unwrap lines (`best.py` keeps printed line breaks);
- add headings and lists from the page images;
- make quote style consistent.

## What to expect

- Vision splices lines across paragraphs even on single-column scans. Most pages of typewritten and multi-column scans end up re-transcribed.
- Reading page images costs 12–18k tokens per page on Opus in full-size jobs, up to 28k in 3-page ones. Tell the user the total before starting a long document.
- Misspellings printed in the PDF are kept.
