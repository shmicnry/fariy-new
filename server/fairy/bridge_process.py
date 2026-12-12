"""Keep TCC-sensitive calls in the signed app's own Launch Services context."""

import os
import subprocess
import tempfile
from pathlib import Path


def run_bridge(
    executable: Path, *args: str, timeout: int, payload: str | None = None
) -> subprocess.CompletedProcess:
    command = [str(executable), *args]
    options = dict(
        capture_output=True, text=True, timeout=timeout, check=False, env={"PATH": os.defpath}
    )
    path = executable.resolve()
    if path.parts[-4:] not in (
        ("FairyMacBridge.app", "Contents", "MacOS", "FairyMacBridge"),
        ("Fairy Desktop.app", "Contents", "MacOS", "FairyMacBridge"),
    ):
        return subprocess.run(command, input=payload, **options)

    # Each action gets its own process and private streams. Never send user input
    # in argv, reuse a running instance, or retry on an ambiguous action outcome.
    app = path.parents[2]
    with tempfile.TemporaryDirectory(prefix="fairy-bridge-") as directory:
        streams = [Path(directory, name) for name in ("stdin", "stdout", "stderr")]
        for stream in streams:
            stream.touch(mode=0o600)
        src, out, err = streams
        if payload is not None:
            src.write_text(payload, encoding="utf-8")
        launch = ["/usr/bin/open", "-n", "-g", "-W"]
        for stream in streams:
            launch.extend(["--" + stream.name, str(stream)])
        launch.extend([str(app), "--args", *args])
        result = subprocess.run(launch, **options)
        # open reports the launch status, not the app's exit code. The bridge
        # writes one JSON reply on success or a single error code on failure.
        output = out.read_text(encoding="utf-8")
        error = err.read_text(encoding="utf-8")
        code = result.returncode or int(not output.strip())
        return subprocess.CompletedProcess(command, code, output, error)
