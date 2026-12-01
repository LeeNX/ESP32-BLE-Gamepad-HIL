"""Append one testcase to a junit file, creating the file if needed -- for checks that aren't pytest tests but
should still land in the CI report (tester/remote-host-check.sh's kept-bond reconnect rounds, its sinput lane).

    python -m hil.junit_add <file.xml> <classname> <name> [--time S] [--failure MSG] [--skipped MSG]

The file keeps the `junit-<board>-<profile>.xml` name summarize.py reads board and profile from, so the case is
counted in that bundle's row; its feature area is the classname minus a `test_` prefix (`test_reconnect` ->
"reconnect"). The suite's tests/failures/skipped/time totals are updated to match.
"""

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def _suite(root):
    return root if root.tag == "testsuite" else root.find("testsuite")


def add(path, classname, name, time_s=0.0, failure=None, skipped=None):
    path = Path(path)
    if path.exists():
        tree = ET.parse(path)
        root = tree.getroot()
        suite = _suite(root)
        if suite is None:  # a <testsuites> with no suite yet
            suite = ET.SubElement(root, "testsuite", name="hil")
    else:
        root = ET.Element("testsuites")
        suite = ET.SubElement(root, "testsuite", name="hil")
        tree = ET.ElementTree(root)
    case = ET.SubElement(
        suite, "testcase", classname=classname, name=name, time=f"{float(time_s):.3f}"
    )
    if failure is not None:
        ET.SubElement(case, "failure", message=failure).text = failure
    elif skipped is not None:
        ET.SubElement(case, "skipped", message=skipped)

    def bump(attr, by):
        try:
            cur = float(suite.get(attr, "0"))
        except ValueError:
            cur = 0.0
        new = cur + by
        suite.set(attr, f"{new:.3f}" if attr == "time" else str(int(new)))

    bump("tests", 1)
    for attr in ("failures", "errors", "skipped"):
        suite.set(attr, suite.get(attr, "0"))
    if failure is not None:
        bump("failures", 1)
    elif skipped is not None:
        bump("skipped", 1)
    bump("time", float(time_s))
    path.parent.mkdir(parents=True, exist_ok=True)
    tree.write(path, encoding="utf-8", xml_declaration=True)


def main(argv):
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("file")
    ap.add_argument("classname")
    ap.add_argument("name")
    ap.add_argument("--time", type=float, default=0.0)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--failure")
    g.add_argument("--skipped")
    a = ap.parse_args(argv)
    add(a.file, a.classname, a.name, a.time, a.failure, a.skipped)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
