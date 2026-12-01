"""Rough ASD-STE100 style checker (stdlib only).

Checks what a script can check reliably: sentence length, semicolons, passive voice,
paragraph length, and a small list of words STE writers replace. The word list is ours,
not the official STE dictionary. Treat the score as a trend line, not a certificate.

    python ste_check.py < answer.txt
"""
import re

REPLACE = {
    "ensure": "make sure", "utilize": "use", "utilise": "use",
    "commence": "start", "terminate": "stop", "prior to": "before",
    "in order to": "to", "facilitate": "help", "leverage": "use",
    "subsequently": "then", "numerous": "many",
}
PASSIVE = re.compile(r"\b(?:is|are|was|were|be|been|being)\s+(?:\w+ly\s+)?(\w+ed|\w+en)\b", re.I)
NOT_PARTICIPLES = {"often", "even", "open", "then", "when", "seven", "eleven", "token", "kitchen"}
IMPERATIVE = {"use", "make", "set", "run", "install", "open", "add", "remove", "do", "stop",
              "start", "put", "get", "turn", "write", "read", "check", "examine", "keep", "close"}
LIST_MARKER = re.compile(r"^\s*(?:[-*+>#]+|\d+[.)])\s*")


def strip_code(text):
    text = re.sub(r"```.*?```", " ", text, flags=re.S)  # drop code blocks
    return re.sub(r"`[^`\n]*`", "CODE", text)          # inline code counts as one word


def sentences(text):
    out = []
    for p in re.split(r"(?<=[.!?])\s+|\n+", text):
        if p.count("|") >= 2:  # markdown table row
            continue
        p = LIST_MARKER.sub("", p).strip(" *_")
        if len(p.split()) > 1:
            out.append(p)
    return out


def check(text):
    text = strip_code(text or "")
    issues, sents = [], sentences(text)
    words = sum(len(s.split()) for s in sents) or 1
    for s in sents:
        n = len(s.split())
        limit = 20 if s.split()[0].lower().strip(",:") in IMPERATIVE else 25
        if n > limit:
            issues.append(("long_sentence", f"{n} words (max {limit}): {s[:60]}"))
        if ";" in s:
            issues.append(("semicolon", s[:60]))
        for m in PASSIVE.finditer(s):
            if m.group(1).lower() not in NOT_PARTICIPLES:
                issues.append(("passive", m.group(0)))
    low = text.lower()
    for bad, good in REPLACE.items():
        stem = bad if " " in bad else bad.rstrip("e")
        for _ in re.finditer(rf"\b{stem}\w*", low):
            issues.append(("word", f"'{bad}' -> '{good}'"))
    for para in re.split(r"\n\s*\n", text):
        if len(sentences(para)) > 6:
            issues.append(("long_paragraph", para.strip()[:60]))
    per100 = len(issues) / words * 100
    # 10 issues per 100 words -> 0
    return {"score": max(0, round(100 - per100 * 10)), "issues": issues, "words": words}


if __name__ == "__main__":
    import sys
    r = check(sys.stdin.read())
    print(f"STE score: {r['score']}/100 over {r['words']} words")
    for kind, detail in r["issues"]:
        print(f"  [{kind}] {detail}")
