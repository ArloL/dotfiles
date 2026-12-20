#!/bin/bash
# usage: ocr.sh file.pdf [page ...]   (default: all pages; reruns only do the missing ones)
# Writes $OCR_WORK/doc/<base>.<dpi>.jsonl and $OCR_WORK/ocr/<base>.jsonl, one line per page.
set -euo pipefail
: "${OCR_WORK:?set it to a working directory of its own for each project}"
here=$(cd "$(dirname "$0")" && pwd)
pdf=$1; shift
base=$(basename "$pdf" .pdf)
tools=${XDG_CACHE_HOME:-$HOME/.cache}/pdf-ocr
mkdir -p "$tools" "$OCR_WORK/doc" "$OCR_WORK/ocr"
for t in vdoc vocr; do
  [ "$tools/$t" -nt "$here/$t.swift" ] || swiftc -O "$here/$t.swift" -o "$tools/$t"
done
n=$(uv run --quiet --with pymupdf python -I -c "import pymupdf,sys;print(len(pymupdf.open(sys.argv[1])))" "$pdf")
[ $# -gt 0 ] || set -- $(seq 1 "$n")

run() { # out tool [dpi]
  local out=$1 tool=$2 dpi=${3:-} missing=() p
  touch "$out"
  for p in "${pages[@]}"; do grep -qE "\"page\":$p[,}]" "$out" || missing+=("$p"); done
  [ ${#missing[@]} -gt 0 ] || return 0
  if [ ${#missing[@]} -eq "$n" ]; then "$tools/$tool" "$pdf" 1 "$n" $dpi > "$out"
  else for p in "${missing[@]}"; do "$tools/$tool" "$pdf" "$p" "$p" $dpi >> "$out"; done; fi
  if grep -q '"error":' "$out"; then
    grep '"error":' "$out" >&2
    grep -v '"error":' "$out" > "$out.ok" || true
    mv "$out.ok" "$out"; echo "FAILED $out" >&2; exit 1
  fi
  for p in "${missing[@]}"; do grep -qE "\"page\":$p[,}]" "$out" || { echo "FAILED $out page $p" >&2; exit 1; }; done
  echo "$out: ${#missing[@]} pages"
}
pages=("$@")
for dpi in 200 300 400 500 600; do run "$OCR_WORK/doc/$base.$dpi.jsonl" vdoc "$dpi"; done
run "$OCR_WORK/ocr/$base.jsonl" vocr
