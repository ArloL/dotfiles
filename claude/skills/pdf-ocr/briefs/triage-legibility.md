You are triaging extracted PDF text for legibility. You see text only, no images.

Input: INFILE. It holds many pages, each starting with a line `=== <file> | page <N> ===` followed by that page's extracted text. Read the whole file (use Read with offset/limit in parts; it can be ~200 KB).

Flag a page when a reader cannot follow or trust its text:
- reading order broken: sentences spliced mid-way into other sentences, columns interleaved, paragraphs out of order, fragments stranded;
- text visibly missing (a sentence breaks off and never resumes, a table or list with most values lost);
- garbage: runs of junk glyphs, foreign-script noise in the text, words mangled so often that sentences are hard to read (e.g. "tho rcsults wcre"), many letters swapped (l/f, rn/m) across the page;
- a table, form or chart whose cells are scattered so that values can't be matched to their rows and columns;
- figure/axis labels or map labels dumped into running prose so the prose is broken up.

Do NOT flag a page for: hyphens vs dashes, line-break hyphenation, missing or straight quotes, a few isolated typos or misread words, commas read as periods unless nearly every sentence is affected, running headers/footers/page numbers in odd places, download watermarks, footnote markers, reference lists that read fine, short figure-label lines that sit on their own and don't break the prose, a page that is nearly empty or only a figure with a few labels.

When unsure, flag it: a flagged page is checked against its image later; an unflagged one is never looked at again.

Output: write a JSON array to OUTFILE, one entry per flagged page: {"file": "<file exactly as in the === line>", "page": N, "problem": "<one short phrase>"}. Write [] if none. Do not edit any other file. Reply with only: pages read, pages flagged.
