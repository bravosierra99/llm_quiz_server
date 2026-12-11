#!/usr/bin/env python3
"""Build the multiplication-facts drill bank (0–12 times tables).

Every fact is a typed, auto-graded question (`"type": "short", "grade": "exact"`):
the learner types the product, the app checks it by text match and records how
long the answer took. One chapter per table ("7s" = 7 × 0 … 7 × 12), so a quiz
can drill one table or mix several. Answers are computed, so they can't be wrong;
each explanation gives a kid-friendly strategy for that fact, shown when it's missed.

Run:  python scripts/build_mult.py   ->  writes banks/multiplication-0-12.json
Ship: ./ops/prod.sh import banks/multiplication-0-12.json   (after the code that
      understands "grade": "exact" is deployed — an older importer silently
      drops it and you get self-graded flashcards)
"""
import json
import os

OUT = os.path.join(os.path.dirname(__file__), "..", "banks", "multiplication-0-12.json")
TABLES = range(0, 13)
FACTORS = range(0, 13)


def explain(n, k):
    """One short strategy line for n × k, written for a young learner."""
    p = n * k
    swap = f" (Same as {k} × {n}.)" if n != k else ""
    if n == 0 or k == 0:
        return f"Anything times 0 is 0: {n} groups of {k} (or {k} groups of {n}) is nothing at all.{swap}"
    if n == 1 or k == 1:
        other = k if n == 1 else n
        return f"Times 1 keeps the number the same: one group of {other} is {other}.{swap}"
    if n == 10 or k == 10:
        other = k if n == 10 else n
        return f"Times 10: put a 0 on the end. {other} → {p}.{swap}"
    if n == 2 or k == 2:
        other = k if n == 2 else n
        return f"Times 2 is a double: {other} + {other} = {p}.{swap}"
    if n == 5 or k == 5:
        other = k if n == 5 else n
        return (f"Times 5 is half of times 10: {other} × 10 = {other * 10}, "
                f"half of that is {p}. (Fives always end in 0 or 5.){swap}")
    if n == 9 or k == 9:
        other = k if n == 9 else n
        tip = ""
        if other <= 10:
            tip = f" The digits of {p} add up to 9."
        return f"Times 9 is times 10, minus one group: {other * 10} − {other} = {p}.{tip}{swap}"
    if n == 11 or k == 11:
        other = k if n == 11 else n
        return f"Times 11 is times 10 plus one more group: {other * 10} + {other} = {p}.{swap}"
    if n == 12 or k == 12:
        other = k if n == 12 else n
        return (f"Times 12 is times 10 plus times 2: {other * 10} + {other * 2} = {p}.{swap}")
    if n == 4 or k == 4:
        other = k if n == 4 else n
        return f"Times 4 is double-double: {other} doubled is {other * 2}, doubled again is {p}.{swap}"
    if n == 8 or k == 8:
        other = k if n == 8 else n
        return (f"Times 8 is double, double, double: {other} → {other * 2} → "
                f"{other * 4} → {p}.{swap}")
    if n == 3 or k == 3:
        other = k if n == 3 else n
        return f"Times 3 is a double plus one more group: {other * 2} + {other} = {p}.{swap}"
    if n == 6 or k == 6:
        other = k if n == 6 else n
        return f"Times 6 is times 5 plus one more group: {other * 5} + {other} = {p}.{swap}"
    # Only 7 × 7 is left.
    return f"7 × 7 = 49. Think 7 × 5 = 35, plus 7 × 2 = 14: 35 + 14 = 49."


TABLE_TIPS = {
    0: "Any number times 0 is 0. Zero groups of something is nothing.",
    1: "Any number times 1 stays the same. One group of 6 is just 6.",
    2: "The 2s are doubles: 2 × 7 is 7 + 7. Every answer is even.",
    3: "The 3s are a double plus one more group: 3 × 6 = 12 + 6 = 18.",
    4: "The 4s are double-double: for 4 × 6, double 6 to get 12, double again to get 24.",
    5: "The 5s count by fives and always end in 0 or 5. Times 5 is half of times 10.",
    6: "The 6s are the 5s plus one more group: 6 × 7 = 35 + 7 = 42.",
    7: "The 7s are the hardest. Split them: 7 × 6 = 5 × 6 + 2 × 6 = 30 + 12 = 42. "
       "Remember 7 × 8 = 56 with 5, 6, 7, 8 (56 = 7 × 8).",
    8: "The 8s are double, double, double: 8 × 6 → 12 → 24 → 48.",
    9: "The 9s are times 10 minus one group: 9 × 6 = 60 − 6 = 54. Up to 9 × 10, "
       "the answer's digits add to 9, and the tens digit is one less than the number you times by.",
    10: "The 10s: put a 0 on the end. 10 × 7 = 70.",
    11: "Up to 11 × 9, the 11s repeat the digit: 11 × 4 = 44. After that, use times 10 "
        "plus one more group: 11 × 12 = 120 + 12 = 132.",
    12: "The 12s are times 10 plus times 2: 12 × 7 = 70 + 14 = 84.",
}


def chapter(n):
    questions = [
        {"type": "short", "grade": "exact", "prompt": f"{n} × {k} = ?",
         "answer": str(n * k), "explanation": f"{n} × {k} = {n * k}. {explain(n, k)}"}
        for k in FACTORS
    ]
    table = "\n".join(f"- {n} × {k} = {n * k}" for k in FACTORS)
    kb = (f"# The {n}s times table\n\n"
          f"**Strategy:** {TABLE_TIPS[n]}\n\n"
          f"**Turn-around facts:** order doesn't matter. {n} × 3 is the same as 3 × {n}, "
          f"so every fact you know in another table works here too.\n\n"
          f"## The table\n{table}\n")
    return {"name": f"{n}s ({n} × 0 to {n} × 12)",
            "source": {"title": f"{n}s times table — strategies", "content": kb},
            "questions": questions}


def build():
    chapters = [chapter(n) for n in TABLES]
    bank = {
        "topic": {
            "name": "Multiplication Facts (0–12)",
            "description": "Times tables 0 through 12 as timed, typed drills. Type the "
                           "answer; it's checked automatically and every answer is timed. "
                           "Fluency target: about 3 seconds or less per fact.",
            "teaching_notes": "The learner is a young child (around 6–7). Use short sentences, "
                              "everyday words, and concrete pictures (groups of objects, "
                              "arrays, skip counting). Teach strategies (doubles, times 10, "
                              "turn-around facts) rather than rote repetition, and be "
                              "encouraging about speed: getting faster comes with practice.",
        },
        "children": chapters,
    }
    total = sum(len(c["questions"]) for c in chapters)
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(bank, f, ensure_ascii=False, indent=2)
    print(f"wrote {os.path.normpath(OUT)}")
    print(f"{len(chapters)} chapters, {total} questions")


if __name__ == "__main__":
    build()
