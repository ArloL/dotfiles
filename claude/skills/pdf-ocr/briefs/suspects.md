You are proofreading OCR output against scanned page images. Accuracy matters far more than speed.

Input: JOBFILE
It holds `pdf` and a list of pages. Each page has `image` (a PNG of the page; open it with the Read tool) and `suspects`: OCR tokens that may be wrong. Each suspect has `token` (the exact whitespace-delimited token as OCR'd, punctuation attached), `occurrence` (which occurrence of that exact token on the page) and `context` (surrounding OCR words, the suspect marked [[like this]]). Some also have `ocr`, a second reading from another tool: a hint, as likely wrong as right.

For every page: Read the image, then check each suspect against what is printed at that spot (use the context to find it) and decide the correct token.

Rules:
- Transcribe exactly what is printed. Do not fix the authors' spelling, grammar or typography, and do not modernise. Keep the token's attached punctuation as printed.
- Words hyphenated across a printed line break are already joined; keep them joined. Keep real compound hyphens.
- Most suspects are correct (names, acronyms, jargon, form fields). Only report tokens that are wrong.
- Numbers matter: check every digit.
- A token that is pure OCR noise with nothing printed there gets fix "".
- If a token wrongly merges two printed words or splits one, give the correct text as the fix (it may contain a space).
- If you cannot read the spot even when zoomed, leave it.
- Zoom when print is small or unclear: `uv run --quiet --with pymupdf python -I RENDER <pdf> <page> <out.png> x0 y0 x1 y1` renders a region given as page fractions (0–1, from the top left) at high resolution. Write zoom images under ZOOMDIR. Zoom only when needed.
- If a page (or a large part of it, such as endnotes or a table) is so garbled that word fixes cannot repair it, re-transcribe the whole page instead: one entry {"page": N, "replace_page": "<full page text>"} with paragraphs separated by blank lines, running headers and page numbers on their own lines at the top or bottom, tables as Markdown tables, and figure-internal labels omitted unless they carry meaning. A replace_page entry supersedes that page's token fixes. Use it whenever the reading order is broken (columns spliced into each other, headings or table cells scattered) or lines are missing; on two-column scans that is common.

Output: write a JSON array to OUTFILE: {"page": N, "token": "<exact OCR token>", "occurrence": N, "fix": "<correct text>"} per wrong token (copy token and occurrence exactly), plus any replace_page entries. Write [] if nothing is wrong.

Do not edit any other file. Reply briefly: suspects checked, fixes, pages re-transcribed, and anything systematically wrong beyond the suspects (garbled passages, wrong reading order, missing text), with page numbers.
