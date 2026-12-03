#!/usr/bin/env python3
"""Run `maestro check-syntax` on every flow in the skill.

Checks each template flow under templates/ in place and each ```yaml block in
the markdown. A block counts as a flow when it has a `---` separator or starts
with a command list item. Commands-only blocks get a stub `appId` header.
Config and CI snippets don't match that test, so they are skipped.

check-syntax fails a flow whose `runFlow`/`runScript`/`addMedia` file is
missing, and a missing file can stop it checking the rest of the flow. Doc
snippets point at illustrative files, so the script creates a stub for each
missing file a snippet names and checks again. Templates get no stubs: their
files ship beside them.

Needs Maestro CLI 2.13.0+ (multi-file `check-syntax --format json`).
Usage: scripts/lint-flows.py [skill_dir]   (MAESTRO_BIN overrides `maestro`)
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

STUB_HEADER = "appId: com.example.lint\n---\n"
STUB_FLOW = STUB_HEADER + "- back\n"
MISSING_FLOW = re.compile(r"Flow file does not exist: file://(\S+)")
MISSING_MEDIA = re.compile(r"Media file at (.+?) in flow file: (\S+) not found")


def is_flow(body):
    if re.search(r"^---\s*$", body, re.M):
        return True
    first = next((l for l in body.splitlines() if l.strip() and not l.lstrip().startswith("#")), "")
    return first.startswith("- ")


def as_flow(body):
    return body if re.search(r"^---\s*$", body, re.M) else STUB_HEADER + body


def doc_snippets(skill_dir):
    for md in sorted(skill_dir.rglob("*.md")):
        text = md.read_text()
        for m in re.finditer(r"^```yaml\n(.*?)^```", text, re.S | re.M):
            if is_flow(m.group(1)):
                yield md, text.count("\n", 0, m.start()) + 2, as_flow(m.group(1))


def check_syntax(maestro, files):
    env = {**os.environ, "MAESTRO_DISABLE_UPDATE_CHECK": "1"}
    proc = subprocess.run([maestro, "check-syntax", "--format", "json", *map(str, files)],
                          capture_output=True, text=True, env=env)
    try:
        report = json.loads(proc.stdout[proc.stdout.index("{"):])
    except ValueError:
        sys.exit(f"check-syntax exited {proc.returncode} without a JSON report:\n{proc.stdout}{proc.stderr}")
    return {str(Path(f["path"]).resolve()): f for f in report["files"]}


def missing_files(result):
    for finding in result["findings"]:
        if m := MISSING_FLOW.search(finding["message"]):
            yield Path(m.group(1))
        elif m := MISSING_MEDIA.search(finding["message"]):
            yield Path(m.group(2)).parent / m.group(1)


def stub_missing(results, snippet_paths, root):
    """Create the missing files the snippets name. Returns whether it made any."""
    made = False
    for path in snippet_paths:
        for missing in missing_files(results[path]):
            missing = missing.resolve()
            if missing.is_relative_to(root) and not missing.exists():
                missing.parent.mkdir(parents=True, exist_ok=True)
                missing.write_text(STUB_FLOW if missing.suffix in (".yaml", ".yml") else "")
                made = True
    return made


def problems(result):
    if result["error"]:
        return [result["error"]]
    found = [f"line {f['line']}: {f['message']} [{f['code']}]" for f in result["findings"]]
    return found + [f"runs a file with problems: {path}" for path in result.get("affectedBy", [])]


def main():
    skill_dir = Path(sys.argv[1] if len(sys.argv) > 1 else "skills/maestro-mobile-testing").resolve()
    repo = skill_dir.parent.parent
    maestro = os.environ.get("MAESTRO_BIN", "maestro")
    templates = {str(t): f"{t.relative_to(repo)}:1"
                 for t in sorted((skill_dir / "templates").rglob("*.yaml")) if is_flow(t.read_text())}
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        snippet_dir = root / "flows" / "nested"   # room for `../` references to stay inside root
        snippet_dir.mkdir(parents=True)
        snippets = {}
        for i, (md, line, body) in enumerate(doc_snippets(skill_dir)):
            path = snippet_dir / f"snippet-{i:03}.yaml"
            path.write_text(body)
            snippets[str(path)] = f"{md.relative_to(repo)}:{line}"
        results = check_syntax(maestro, [*templates, *snippets])
        while stub_missing(results, snippets, root):
            results = check_syntax(maestro, [*templates, *snippets])

    checked = {**templates, **snippets}
    failed = [(where, errs) for path, where in checked.items() if (errs := problems(results[path]))]
    for where, errs in failed:
        print(f"{where}: {' | '.join(errs[:3])}")
    print(f"{len(checked)} flows checked, {len(failed)} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
