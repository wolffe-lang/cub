#!/usr/bin/env python3
"""The prepared CI image is the one the tests run in (#105).

    ci/container-tag-test.py   (after tools/fetch-lair has staged the engine into .lair/)

tools/ci-container.py prepares, caches and restores the engine's Linux image,
then runs the tests through the staged .lair/tools/in-container, which looks
the image up by its own tag and builds one if it finds none. If the two name
the image from different inputs, the cached image is loaded for nothing and a
second, cold build runs inside the timed test step. Each row prints PASS or
FAIL by name, reads no network, and has no skip: a row that cannot reach a
verdict (no staged engine) FAILs.

- container-tag-is-in-container's: tools/ci-container.py's tag for this tree
  is the tag the staged in-container computes for it.
- container-tag-covers-apt-retry / container-tag-covers-bootstrap: changing
  the engine's ci/apt-retry or a file under ci/bootstrap/ changes the tag.
- container-key-covers-the-inputs: every cache key of the prepared image in
  .github/workflows/ci.yml hashes the Containerfile, apt-retry and bootstrap/*.

Ends with CONTAINER-TAG-ROWS rows=N failed=M. Exit 0 all pass; 1 any FAIL.
"""
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / '.github' / 'workflows' / 'ci.yml'


def helper():
    spec = importlib.util.spec_from_file_location('ci_container', ROOT / 'tools' / 'ci-container.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def staged():
    if not (ROOT / '.lair' / 'LAIR-REV').exists():
        raise RuntimeError('.lair/LAIR-REV does not exist: run tools/fetch-lair first')
    return ROOT / '.lair'


def in_container_tag(lair):
    """The tag the staged in-container computes: its own sha256sum line, run as it is."""
    text = (lair / 'tools' / 'in-container').read_text()
    m = re.search(r'^\s*tag=(\$\(cat .*\| sha256sum \| cut -c1-16\))\s*$', text, re.M)
    if not m:
        raise RuntimeError('the staged tools/in-container has no `tag=$(cat ... | sha256sum | cut -c1-16)` line')
    out = subprocess.run(['sh', '-c', 'LAIR_ROOT="$1"; printf %s ' + m[1], 'sh', str(lair)],
                         capture_output=True, text=True, check=True)
    image = re.search(r'^image="([^"$]*)\$tag"', text, re.M)
    return (image[1] if image else 'localhost/pack-ci:') + out.stdout.strip()


def row_same_tag():
    lair = staged()
    mine, theirs = helper().image_name(ROOT), in_container_tag(lair)
    return '' if mine == theirs else 'tools/ci-container.py names %s, in-container %s' % (mine, theirs)


def changed_tag(edit):
    lair = staged()
    with tempfile.TemporaryDirectory(prefix='cub-container-tag.') as d:
        root = Path(d)
        shutil.copytree(lair / 'ci', root / '.lair' / 'ci')
        before = helper().image_name(root)
        edit(root / '.lair' / 'ci')
        after = helper().image_name(root)
    return before != after


def row_apt_retry():
    def edit(ci):
        with open(ci / 'apt-retry', 'a') as f:
            f.write('\n# a changed ladder\n')
    return '' if changed_tag(edit) else 'a changed ci/apt-retry leaves the tag as it was'


def row_bootstrap():
    def edit(ci):
        first = sorted((ci / 'bootstrap').glob('*'))[0]
        first.write_bytes(first.read_bytes() + b'\0')
    return '' if changed_tag(edit) else 'a changed file under ci/bootstrap/ leaves the tag as it was'


def row_keys():
    keys = re.findall(r"key: lair-container-v\d+-\$\{\{ runner\.os \}\}-\$\{\{ runner\.arch \}\}-\$\{\{ hashFiles\(([^)]*)\) \}\}",
                      WORKFLOW.read_text())
    if not keys:
        return 'no lair-container cache key in ci.yml'
    want = ("'.lair/ci/Containerfile'", "'.lair/ci/apt-retry'", "'.lair/ci/bootstrap/*'")
    short = [k for k in keys if not all(w in k for w in want)]
    return '' if not short else '%d of %d keys hash less than %s' % (len(short), len(keys), ', '.join(want))


def main():
    rows = [("container-tag-is-in-container's", row_same_tag), ('container-tag-covers-apt-retry', row_apt_retry),
            ('container-tag-covers-bootstrap', row_bootstrap), ('container-key-covers-the-inputs', row_keys)]
    failed = 0
    for name, row in rows:
        try:
            why = row()
        except Exception as e:
            why = '%s: %s' % (type(e).__name__, e)
        if why:
            failed += 1
            print('FAIL %s %s' % (name, why), flush=True)
        else:
            print('PASS %s' % name, flush=True)
    print('CONTAINER-TAG-ROWS rows=%d failed=%d' % (len(rows), failed), flush=True)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
