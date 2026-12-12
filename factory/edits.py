"""Parse and apply SEARCH/REPLACE edit blocks produced by the coder model.

Format the model must use (see prompts/build.md):

FILE: path/relative/to/repo
<<<<<<< SEARCH
exact existing lines (empty = create or overwrite the whole file)
=======
new lines
>>>>>>> REPLACE
"""
import os
import re

BLOCK_RE = re.compile(
    r"FILE:\s*`?([^\n`]+?)`?\s*\n(?:```[^\n]*\n)?<{5,9} SEARCH\s*\n(.*?)\n?={5,9}\s*\n(.*?)\n?>{5,9} REPLACE",
    re.S,
)
NEED_RE = re.compile(r"NEED_FILES:\s*(.+)")
# top-level and method definitions in common languages, used to catch whole-file rewrites that drop code
DEF_RE = re.compile(r"^\s*(?:async\s+)?(?:def|class|function|interface|type)\s+([A-Za-z_]\w*)"
                    r"|^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_]\w*)\s*=\s*(?:async\s*)?\(", re.M)
# Fallback many open models use: "FILE: path" then a fenced code block, with no SEARCH/REPLACE markers.
FENCED_FILE_RE = re.compile(r"FILE:\s*`?([^\n`]+?)`?\s*\n```[^\n]*\n(.*?)\n```", re.S)


INNER_FILE_RE = re.compile(r"```[^\n]*\n\s*FILE:\s*`?([^\n`]+?)`?\s*\n(.*?)\n```", re.S)


def parse(text):
    edits = [(p.strip(), s, r) for p, s, r in BLOCK_RE.findall(text)]
    if not edits:
        # whole-file writes, only when the reply has no SEARCH/REPLACE blocks at all
        edits = [(p.strip(), "", body) for p, body in FENCED_FILE_RE.findall(text) if "<<<<<<<" not in body]
    if not edits:
        # "```\nFILE: path\n=======\n<whole file>\n```": the FILE line inside the fence, markers half-written
        for p, body in INNER_FILE_RE.findall(text):
            body = re.sub(r"^(<{5,9} SEARCH\s*\n)?={5,9}\s*\n", "", body)
            body = re.sub(r"\n>{5,9} REPLACE\s*$", "", body)
            if "<<<<<<<" not in body and "=======" not in body:
                edits.append((p.strip(), "", body))
    need = []
    m = NEED_RE.search(text)
    if m:
        need = [x.strip(" `'\"") for x in re.split(r"[,\s]+", m.group(1)) if x.strip(" `'\"")]
    return edits, need


def _safe_path(repo, path):
    full = os.path.realpath(os.path.join(repo, path))
    if not full.startswith(os.path.realpath(repo) + os.sep):
        raise ValueError("path escapes repo: %s" % path)
    if "/.git/" in full + "/" or "/.factory/" in full + "/":
        raise ValueError("refusing to edit protected path: %s" % path)
    return full


def apply(repo, edits):
    """Apply edits; return (changed_files, errors). Each edit is all-or-nothing per block."""
    changed, errors = [], []
    originals = {}   # path -> content before this reply's edits (None = new file)
    for path, search, replace in edits:
        if path not in originals:
            try:
                with open(_safe_path(repo, path), errors="replace") as f:
                    originals[path] = f.read()
            except (OSError, ValueError):
                originals[path] = None
        try:
            full = _safe_path(repo, path)
        except ValueError as e:
            errors.append(str(e))
            continue
        if not search.strip():
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w") as f:
                f.write(replace if replace.endswith("\n") else replace + "\n")
            changed.append(path)
            continue
        if not os.path.exists(full):
            errors.append("%s: file does not exist (use an empty SEARCH to create it)" % path)
            continue
        src = open(full).read()
        new = None
        if src.count(search) == 1:
            new = src.replace(search, replace, 1)
        elif src.count(search) > 1:
            errors.append("%s: SEARCH text appears %d times; add more context lines" % (path, src.count(search)))
            continue
        else:
            new = _fuzzy_replace(src, search, replace)
        if new is None:
            first = next((l.strip() for l in search.split("\n") if l.strip()), "")
            n_lines = src.count("\n") + 1
            errors.append("%s: SEARCH text not found (its first line `%s` %s). Copy lines exactly from CURRENT FILES%s."
                          % (path, first[:80], "is in the file but the following lines differ" if first and first in src
                             else "does not exist in the file",
                             "; the file has only %d lines, so you may instead rewrite it whole with an empty SEARCH" % n_lines
                             if n_lines < 80 else ""))
            continue
        with open(full, "w") as f:
            f.write(new)
        changed.append(path)
    # Guard: a reply must not silently delete existing functions, methods or classes (small models often
    # "replace" an old method with the new one). Undo that file's edits and say exactly what was dropped.
    for path in sorted(set(changed)):
        before = originals.get(path)
        if before is None:
            continue
        full = _safe_path(repo, path)
        with open(full, errors="replace") as f:
            lost = sorted(definitions(before) - definitions(f.read()))
        if lost:
            with open(full, "w") as f:
                f.write(before)
            changed.remove(path)
            errors.append("%s: your edits DELETE existing code: %s. Keep every existing function, method and class "
                          "exactly as it is and ADD the new code next to it (use a SEARCH that anchors on the last lines of "
                          "the class, and put those lines back in REPLACE followed by your new code). This file's edits were undone."
                          % (path, ", ".join(lost)))
    return sorted(set(changed)), errors


def definitions(text):
    return {a or b for a, b in DEF_RE.findall(text)}


def _fuzzy_replace(src, search, replace):
    """Match ignoring trailing whitespace and indentation differences, line by line."""
    s_lines = [l.strip() for l in search.strip("\n").split("\n")]
    lines = src.split("\n")
    n = len(s_lines)
    hits = [i for i in range(len(lines) - n + 1) if [l.strip() for l in lines[i:i + n]] == s_lines]
    if len(hits) != 1:
        return None
    i = hits[0]
    return "\n".join(lines[:i] + replace.strip("\n").split("\n") + lines[i + n:])
