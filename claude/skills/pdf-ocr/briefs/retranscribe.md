You are fixing extracted text of PDF pages that a triage pass flagged as hard to read. Accuracy matters far more than speed.

PDF: PDFFILE
Pages:
PAGELIST

For each page: open the image with the Read tool and compare it with the current text.
- If the current text is in fact readable (right reading order, no garbage, nothing important missing, tables usable), skip the page. Dashes, hyphens, quote styles and isolated typos do not matter.
- Otherwise re-transcribe the whole page from the image.

Zoom when print is small: `uv run --quiet --with pymupdf python -I RENDER <pdf> <page> <out.png> x0 y0 x1 y1` renders a region given as page fractions (0–1, from the top left). Write zoom images under ZOOMDIR. Check every number in tables against a zoom.

Transcribe exactly what is printed; do not fix the authors' spelling or modernise. Join words hyphenated across a printed line break; keep real compound hyphens. Paragraphs separated by blank lines, running header and page number on their own lines at the top or bottom, tables as Markdown tables (escape | inside cells), figure-internal labels (axes, ticks, legends, map labels) omitted unless they carry meaning that the caption lacks, captions kept, download watermarks dropped. Keep the current text's conventions where they are sensible (straight quotes, no italics markup). Use the current text to recover words that are hard to read in the image, but the image decides.

Output: write a JSON array to OUTFILE with one entry {"page": N, "replace_page": "<full page text>"} per re-transcribed page; [] if none. Do not edit any other file. Reply briefly: pages re-transcribed, pages skipped as readable, anything you could not read.
