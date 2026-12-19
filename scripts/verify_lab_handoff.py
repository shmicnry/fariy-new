"""Opt-in offline experiment. Change only the initial selection on real guest controls.

Cross-format hints are injected here to test solver generalization. No scheduling
policy is changed and nothing is promoted to the owner's skill history.
"""

import os
import secrets
from hashlib import sha256
from pathlib import Path

from fairy import lab_course, lab_runtime


class Fixture:
    def __init__(self, guest, selected):
        self.guest = guest
        self.selected = selected

    def step(self, op):
        frame = self.guest.step(op)
        if op == "open" and self.selected:
            assert not frame.get("blocked") and "select" in frame["available"]
            selection = self.guest.step("select")
            assert not selection.get("blocked") and selection["selected"]
            frame = self.guest.step("observe")
            assert frame["selected"] and "copy" in frame["available"]
        return frame


def run():
    if os.getenv("FAIRY_VERIFY_LAB") != "offline-clones":
        raise SystemExit("Requires explicit offline lab")
    catalog = lab_runtime.inventory()

    def target(fmt):
        choices = [key for key, entry in catalog.items() if fmt in entry["types"]]
        if len(choices) != 1:
            raise SystemExit(f"Expected one enrolled {fmt} handler")
        return choices[0]

    source, dest = target("png"), target("txt")
    if source == dest:
        raise SystemExit("Requires different applications")

    def freeze():
        return [sha256(Path(m.__file__).read_bytes()).hexdigest() for m in (lab_course, lab_runtime)]

    def guard():
        if not lab_runtime.available(active=True):
            raise lab_course.Stopped("guard")

    frozen = freeze()
    prior = []
    markers = set()
    for phase, app, fmt, selected in [
        ("source", source, "png", False),
        ("transfer", dest, "txt", True),
        ("repair", dest, "txt", False),
    ]:
        entry = catalog[app]
        for repeat in range(2):
            assert lab_runtime.available() and lab_runtime.inventory() == catalog
            sample = secrets.token_hex(16)
            assert sample not in markers
            markers.add(sample)
            job = {
                "app": app,
                "format": fmt,
                "sample": sample,
                "identity": [None, entry["version"], entry["baseline"]],
            }
            with lab_runtime.session(job, guard) as guest:
                result = lab_course.solve(Fixture(guest, selected), "capture", sample, prior, guard)
            assert freeze() == frozen
            print(phase, repeat, app, result["method"], result["reused"], result["repaired"], flush=True)
            if repeat or phase == "transfer":
                assert result["method"] == prior and result["reused"] == len(prior)
            elif phase == "repair":
                assert result["repaired"] and result["method"] != prior
            prior = result["method"]
    assert lab_runtime.inventory() == catalog
    print("Distinct samples", len(markers), "unchanged", frozen)


if __name__ == "__main__":
    run()
