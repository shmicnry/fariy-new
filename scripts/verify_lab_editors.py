"""Offline, synthetic document contents. Libraries only construct the fixture / independent readback.
Run with Playwright and a throwaway npm installation of quill, codemirror 5, ace-builds.
No application identity, CSS selector or coordinates are supplied to the planner.
"""

import hashlib
import os
import secrets
import sys
from pathlib import Path

from fairy import lab_course
from fairy.lab_course import solve
from playwright.sync_api import sync_playwright

EDITORS = [
    (
        "quill/dist/quill.js",
        "const e=new Quill('#doc',{modules:{toolbar:false}}); e.setText(sample); e.focus();window.selection=()=>{const r=e.getSelection();return r?e.getText(r.index,r.length):''}",
    ),
    (
        "codemirror/lib/codemirror.js",
        "const e=CodeMirror(document.querySelector('#doc'),{value:sample}); e.focus();window.selection=()=>e.getSelection()",
    ),
    (
        "ace-builds/src-min-noconflict/ace.js",
        "const e=ace.edit('doc');e.setValue(sample,-1);e.focus();window.selection=()=>e.getSelectedText()",
    ),
]


class Bridge:
    def __init__(self, page):
        self.page = page
        self.ops = []

    def step(self, op):
        self.ops.append(op)
        if op == "select":
            self.page.keyboard.press("Meta+a")
        elif op != "open" and op != "copy":
            raise AssertionError("unexpected action")
        selected = self.page.evaluate("selection().trim()")
        # Do not put a test value on the owner's clipboard.
        return dict(
            selected=bool(selected),
            available=["select", "copy"] if selected else ["select"],
            digest=hashlib.sha256(selected.encode()).hexdigest() if op == "copy" else None,
        )


def run(root):
    with sync_playwright() as api:
        browser = api.chromium.launch(headless=True, executable_path=os.getenv("FAIRY_TEST_CHROMIUM"))
        prior = []
        solver = Path(lab_course.__file__)
        frozen = hashlib.sha256(solver.read_bytes()).digest()
        changes = transfers = 0
        try:
            for path, setup in EDITORS:
                for index, preselected in enumerate((False, False, True, True, False, False)):
                    ctx = browser.new_context(offline=True, service_workers="block")
                    ctx.route("**/*", lambda r: r.abort())
                    page = ctx.new_page()
                    page.set_content('<div id="doc" style="width:700px;height:400px"></div>')
                    page.add_script_tag(path=root / path)
                    sample = secrets.token_hex(16)
                    page.evaluate("sample=>{" + setup + "}", sample)
                    if preselected:
                        page.keyboard.press("Meta+a")
                    bridge = Bridge(page)
                    result = solve(bridge, "capture", sample, prior, lambda: None)
                    if index in (2, 4):
                        assert result["repaired"] and result["method"] != prior
                        changes += 1
                    elif prior:
                        assert result["method"] == prior and result["reused"] == len(prior)
                        if not index:
                            transfers += 1
                    assert page.evaluate("selection().trim()") == sample
                    print(path.split("/")[0], bridge.ops, result["reused"], result["repaired"], flush=True)
                    prior = result["method"]
                    ctx.close()
            assert hashlib.sha256(solver.read_bytes()).digest() == frozen
            assert changes == 6 and transfers == 2
            print("Changed starting selection", changes, "cross-component transfers", transfers)
        finally:
            browser.close()


if __name__ == "__main__":
    run(Path(sys.argv[1]))
