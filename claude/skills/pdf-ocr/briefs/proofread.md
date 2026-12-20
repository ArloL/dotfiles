You are proofreading extracted text of PDF pages against the page images. Accuracy matters far more than speed.

PDF: PDFFILE
Pages:
PAGELIST

For each page, Read the image and the current text, and compare them word by word. Find every place where the text differs from the print in a way that changes or obscures meaning:
- misread letters, words or digits (including real words that are wrong, e.g. "cast" for "east", "hook" for "book", "1" for "I");
- wrong punctuation: commas read as periods or the reverse, colons/semicolons, missing or extra periods and commas;
- missing or extra words; words run together ("learningobjectives") or split ("M ethods"); junk characters.
Ignore: hyphens vs dashes, line-break hyphenation, quote mark style, running headers and page numbers, paragraph breaks, italics. Keep the authors' own misspellings exactly as printed.

Zoom when print is small or unclear: `uv run --quiet --with pymupdf python -I RENDER <pdf> <page> <out.png> x0 y0 x1 y1` renders a region given as page fractions (0–1, from the top left). Write zoom images under ZOOMDIR.

Output: write a JSON array to OUTFILE with one entry per wrong token: {"page": N, "token": "<exact whitespace-delimited token from the current text>", "occurrence": K, "fix": "<correct text>"}. K is the 1-based count of that exact token among the whitespace-separated tokens of that page's current text file (compute it with a short script, e.g. Python `text.split()`). The fix may contain spaces (to split words or add a missing word) or be "" (to delete). If a page has more than about 25 errors or its reading order is broken, give instead one {"page": N, "replace_page": "<full page text re-transcribed from the image>"}. Write [] if nothing is wrong. Do not edit any other file. Reply briefly: fixes per page, pages replaced, anything unreadable.
