"""How often is the AI's suggestion right? Uses made up files whose real meaning is known.

  cd web && WRITE_SETS=/tmp/sets.json npx vitest run && cd ..
  OPENROUTER_API_KEY=... uv run python scripts/eval_ai.py /tmp/sets.json 30

Without a key it only checks that the reader copes with every file.
"""

import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "backend"))
from lab import ai
from lab.parse import make_plan, read_rows, read_table, simple

sets = json.loads(Path(sys.argv[1]).read_text())
files = [file for group in sets for file in group]


def memory(truth):
    return {
        "columns": {simple(h): c for h, c in truth["columns"].items()},
        "words": {c: {simple(w): r for w, r in words.items()} for c, words in truth["words"].items()},
    }


trouble = Counter()
for group in sets:
    for file, taught_by in zip(group, (group[0], group[0], group[2])):
        table = read_table(file["text"].encode())
        plan = make_plan(table, memory(taught_by["truth"]))
        assert table.machine == file["machine"] and not plan.ask_columns and not plan.ask_words, file["text"]
        rows, problems = read_rows(table, plan)
        covered = len(rows) + sum(max(1, len(p.get("options", []))) for p in problems)
        assert len(rows) >= 3 and covered == len(table.rows)
        trouble.update(
            p["problem"].split(":")[0].split(" is in ")[-1].split(" has ")[0][:12] for p in problems
        )
print(f"{len(files)} files read correctly once taught. Problems reported:", dict(trouble))

if "OPENROUTER_API_KEY" in os.environ:

    def score(file):
        table = read_table(file["text"].encode())
        plan = make_plan(table, None)
        start = time.time()
        said = ai.suggest(table, plan.ask_columns, plan.ask_words, {c for c in plan.columns.values() if c})
        took, results = time.time() - start, []
        for header in plan.ask_columns:
            results.append(
                ("column", header, file["truth"]["columns"][header], said["columns"].get(header, (None,))[0])
            )
        for column, words in file["truth"]["words"].items():
            for word, right in words.items():
                results.append(
                    (
                        "word",
                        f"{column}: {word}",
                        right,
                        said["words"].get((column, simple(word))),
                    )
                )
        return took, results

    chosen = [group[i % 3] for i, group in enumerate(sets[: int(sys.argv[2])])]
    with ThreadPoolExecutor(6) as pool:
        scored = list(pool.map(score, chosen))
    for kind in ("column", "word"):
        found = [r for _, results in scored for r in results if r[0] == kind]
        wrong = [r for r in found if r[3] and r[3] != r[2]]
        blank = [r for r in found if not r[3] and r[2]]
        print(f"{kind}s: {len(found)} asked, {len(wrong)} wrong, {len(blank)} left for the person")
        for (_, what, right, said), n in Counter(wrong + blank).most_common(12):
            print(f"   {n}x {what!r}: said {said!r}, right is {right!r}")
    times = sorted(t for t, _ in scored)
    print(f"typical wait {times[len(times) // 2]:.1f}s, longest {times[-1]:.1f}s")
