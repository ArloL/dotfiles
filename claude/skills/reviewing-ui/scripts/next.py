"""Show a newcomer one picture at a time: store the answer on stdin, print the next step.

Usage: next.py FOLDER, with FOLDER/steps.json; answers go to FOLDER/answers.md.
"""
import json
import sys
from pathlib import Path

folder = Path(sys.argv[1])
steps = json.loads((folder / "steps.json").read_text())
answers = folder / "answers.md"
position = folder / "position"
answer = sys.stdin.read().strip()
shown = int(position.read_text()) if position.exists() else 0

if shown and not answer:
    sys.exit("Answer the current picture first: pipe your text into this command.")
if shown > len(steps):
    sys.exit("All pictures are answered.")
if shown:
    with answers.open("a") as out:
        out.write(f"## Picture {shown}\n\n{answer}\n\n")

position.write_text(str(shown + 1))
if shown == len(steps):
    print("That was the last picture.")
else:
    step = steps[shown]
    print(f"Picture {shown + 1} of {len(steps)}")
    print(f"Your aim: {step['aim']}")
    print(f"What happened: {step.get('happened') or 'nothing yet'}")
    print(f"Open: {step['image']}")
