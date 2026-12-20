You are checking extracted PDF text for errors made by text extraction or by an old OCR layer embedded in a scanned PDF. You see text only, no images.

Input: INFILE (up to ~200 KB). It holds many pages, each starting with `=== <file> | page <N> ===`. Read the whole file in parts with Read offset/limit.

Flag a page if it shows at least two errors of these kinds, which a reader would stumble on:
- OCR-style misreads: wrong letters or digits ("tbe", "rn" for "m", "1" for "l" or "I", "0" for "o", "cl" for "d"), non-words, real words that make no sense in context ("cast" for "east");
- punctuation misreads: commas read as periods or the reverse ("Company F. 2d Battalion. fighting"), stray or missing periods/commas that break sentences;
- extraction artifacts: words run together ("learningobjectives"), words split ("M ethods", "ar chitecture"), junk characters or symbols inside words.

Do NOT flag: the authors' own occasional typos when the text is otherwise clean (born-digital text is usually clean, so one odd word is likely the author's), hyphens vs dashes, quote style, line-break hyphenation, citation punctuation in reference lists ("Smith, J. (1990). title. journal"), abbreviations, headers/footers, page numbers, layout.

Output: write a JSON array to OUTFILE, one entry per flagged page: {"file": "<file exactly as in the === line>", "page": N, "problem": "<two or three errors you saw>"}. Write [] if none. Do not edit any other file. Reply with only: pages read, pages flagged.
