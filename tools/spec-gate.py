#!/usr/bin/env python3
# ------------------------------------------------------------------------------
# OraDBA - Oracle Database Infrastructure and Security, 5630 Muri, Switzerland
# ------------------------------------------------------------------------------
# Name.......: spec-gate.py
# Author.....: Stefan Oehrli (oes) stefan.oehrli@oradba.ch
# Editor.....: Stefan Oehrli
# Date.......: 2026-12-18
# Version....: v0.1.0
# Purpose....: Clean-room gate - prove the specification carries no names from a
#              reference code base and no terms from a forbidden-term list.
# Notes......: Run by the specifying session only. The reference tree is passed
#              as an argument and never stored here. Forbidden terms are passed
#              as a file outside this repository and are never written to the
#              report. A gate that checked nothing is a failed gate.
# License....: Apache License Version 2.0, January 2004 as shown
#              at http://www.apache.org/licenses/
# ------------------------------------------------------------------------------
"""Clean-room specification gate.

Collects every name from a reference code base (Python via the ast module,
Terraform and shell via regular expressions), removes names that come from
public API documentation (allow file, one entry per line with its source),
and reports every occurrence of a remaining name in the specification files.

Which names are checked:

* every compound name - it contains an underscore, a hyphen, a digit or an
  inner capital letter (snake_case, CamelCase, UPPER_CASE, kebab-case)
* every single word that is NOT an English dictionary word (for example an
  invented module name)

Plain dictionary words ("record", "page", "state") cannot be told apart from
prose and are counted as collected but not matched; the report says how many.
"""

import argparse
import ast
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

DICT_FILE = Path("/usr/share/dict/words")
WORD_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*")
HCL_NAME_RE = re.compile(
    r'^\s*(?:resource|data)\s+"[a-z0-9_]+"\s+"([A-Za-z0-9_-]+)"'
    r'|^\s*(?:variable|output|module|locals?)\s+"?([A-Za-z0-9_-]+)"?'
    r'|^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=', re.MULTILINE)
SH_NAME_RE = re.compile(
    r'^\s*(?:function\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(\)'
    r'|\b(?:local|readonly|export|declare(?:\s+-\w+)?)\s+([A-Za-z_][A-Za-z0-9_]*)'
    r'|^\s*([A-Za-z_][A-Za-z0-9_]*)=', re.MULTILINE)
STRING_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:[_-][A-Za-z0-9]+)+$")
OCID_RE = re.compile(r"ocid1\.[a-z0-9]+\.[a-z0-9-]*\.[a-z0-9-]*\.[a-z0-9]{20,}")


def load_dictionary():
    if not DICT_FILE.is_file():
        sys.exit(f"ERROR: dictionary {DICT_FILE} missing - the gate cannot decide "
                 "which single words are names")
    return {w.strip().lower() for w in DICT_FILE.read_text(errors="ignore").splitlines() if w.strip()}


def is_dictionary_word(word, dictionary):
    low = word.lower()
    if low in dictionary:
        return True
    # inflected forms the word list does not carry (required, newest, retries)
    for suffix, repl in (("s", ""), ("es", ""), ("ed", ""), ("d", ""), ("ing", ""), ("ing", "e"),
                         ("er", ""), ("ers", ""), ("est", ""), ("ies", "y"), ("ied", "y"),
                         ("ly", ""), ("ped", ""), ("ted", ""), ("ped", "p"), ("ted", "t")):
        if low.endswith(suffix) and low[: -len(suffix)] + repl in dictionary:
            return True
    return False


def is_compound(name):
    return ("_" in name or "-" in name or any(c.isdigit() for c in name)
            or re.search(r"[a-z][A-Z]", name) is not None)


def python_names(path):
    names = set()
    try:
        tree = ast.parse(path.read_text(errors="ignore"))
    except SyntaxError as exc:
        print(f"WARN: {path}: not parseable ({exc}), falling back to regex", file=sys.stderr)
        return set(WORD_RE.findall(path.read_text(errors="ignore")))
    names.add(path.stem)
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if not isinstance(node, ast.ClassDef):
                for arg in node.args.args + node.args.kwonlyargs + node.args.posonlyargs:
                    names.add(arg.arg)
        elif isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.keyword) and node.arg:
            names.add(node.arg)
        elif isinstance(node, ast.alias):
            names.update(p for p in (node.name.split(".") + [node.asname or ""]) if p)
        elif (isinstance(node, ast.Constant) and isinstance(node.value, str)
              and len(node.value) >= 4 and STRING_NAME_RE.match(node.value)):
            # identifier-shaped literals: env variable names, metric names, keys
            names.add(node.value)
    return names


def regex_names(path, pattern):
    text = path.read_text(errors="ignore")
    names = {g for m in pattern.finditer(text) for g in m.groups() if g}
    names.add(path.stem)
    # quoted identifier-shaped strings (display names, keys, metric names)
    for lit in re.findall(r'"([^"\s$]{4,})"', text):
        if STRING_NAME_RE.match(lit):
            names.add(lit)
    return names


def collect(reference_dirs):
    names = set()
    files = 0
    for root in reference_dirs:
        for path in sorted(Path(root).rglob("*")):
            if not path.is_file() or ".terraform" in path.parts:
                continue
            if path.suffix == ".py":
                names |= python_names(path)
            elif path.suffix in (".tf", ".hcl"):
                names |= regex_names(path, HCL_NAME_RE)
            elif path.suffix == ".sh" or path.name == "Containerfile" or path.name == "Dockerfile":
                names |= regex_names(path, SH_NAME_RE)
            else:
                continue
            files += 1
    return names, files


def load_allow(path):
    allow = set()
    for line in Path(path).read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, sep, source = line.partition("|")
        if not sep or not source.strip():
            sys.exit(f"ERROR: allow entry without source: {line!r}")
        allow.add(name.strip())
    return allow


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--reference", action="append", required=True,
                    help="directory of the reference code base (repeatable)")
    ap.add_argument("--spec", default="docs/spec", help="specification directory")
    ap.add_argument("--allow", default="tools/spec-gate-allow.txt")
    ap.add_argument("--terms-file", required=True,
                    help="forbidden terms, one per line, kept OUTSIDE this repo")
    ap.add_argument("--report", default="docs/spec/gate-report.md")
    args = ap.parse_args()

    dictionary = load_dictionary()
    collected, files = collect(args.reference)
    allow = load_allow(args.allow)
    checked = sorted(n for n in collected - allow
                     if len(n) >= 3 and (is_compound(n) or not is_dictionary_word(n, dictionary)))
    skipped_words = len([n for n in collected - allow if n not in checked])
    checked_set = set(checked)

    terms = [t.strip() for t in Path(args.terms_file).read_text().splitlines()
             if t.strip() and not t.startswith("#")]
    spec_files = sorted(p for p in Path(args.spec).glob("*.md") if p.name != Path(args.report).name)

    name_hits, term_hits, ocid_hits, code_hits = [], [], [], []
    for spec in spec_files:
        in_fence, lang = False, ""
        for lineno, line in enumerate(spec.read_text().splitlines(), 1):
            fence = re.match(r"^\s*```(\w*)", line)
            if fence:
                in_fence = not in_fence
                lang = fence.group(1) if in_fence else ""
                if in_fence and lang in ("python", "py", "hcl", "terraform", "bash", "sh"):
                    code_hits.append(f"{spec.name}:{lineno} fenced {lang} block")
            for token in WORD_RE.findall(line):
                for cand in {token, *token.split("-")} if "-" in token else {token}:
                    if cand in checked_set:
                        name_hits.append(f"{spec.name}:{lineno} `{cand}`")
            low = line.lower()
            if any(re.search(r"(?<![a-z0-9])" + re.escape(t.lower()) + r"(?![a-z0-9])", low)
                   for t in terms):
                term_hits.append(f"{spec.name}:{lineno} forbidden term (not named here)")
            if OCID_RE.search(line):
                ocid_hits.append(f"{spec.name}:{lineno}")

    problems = []
    if files == 0 or len(checked) == 0:
        problems.append("nothing checked - reference empty or not readable")
    if not spec_files:
        problems.append("no specification files found")
    if not terms:
        problems.append("forbidden-term list is empty")
    result = "PASS" if not (problems or name_hits or term_hits or ocid_hits or code_hits) else "FAIL"

    now = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    out = [
        "# Specification gate report", "",
        f"Generated {now} by `tools/spec-gate.py`. The reference code base is not part of this repository;",
        "the forbidden-term list is passed as a file outside it and is not reproduced here.", "",
        "| Measure | Value |", "| --- | --- |",
        f"| Reference files scanned | {files} |",
        f"| Names collected from the reference | {len(collected)} |",
        f"| Removed as public API names (allow file) | {len(collected & allow)} |",
        f"| Plain dictionary words, not matchable in prose | {skipped_words} |",
        f"| Names checked against the specification | {len(checked)} |",
        f"| Specification files checked | {len(spec_files)} |",
        f"| Forbidden terms checked | {len(terms)} |",
        f"| Name hits | {len(name_hits)} |",
        f"| Forbidden-term hits | {len(term_hits)} |",
        f"| OCID hits | {len(ocid_hits)} |",
        f"| Fenced code blocks (python, hcl, shell) | {len(code_hits)} |",
        "",
        "Checked files:", "", *[f"- `{p.name}`" for p in spec_files], "",
    ]
    if problems:
        out += ["## Problems", ""] + [f"- {p}" for p in problems] + [""]
    if name_hits or term_hits or ocid_hits or code_hits:
        out += ["## Hits", ""] + [f"- {h}" for h in name_hits + term_hits + ocid_hits + code_hits] + [""]
    out.append(f"RESULT: {result}")
    Path(args.report).write_text("\n".join(out) + "\n")
    print("\n".join(out))
    return 0 if result == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
