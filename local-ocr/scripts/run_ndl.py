# /// script
# requires-python = ">=3.11,<3.13"
# dependencies = ["ndlocr-lite==2.0.0"]
# ///
"""Read a job's pages with NDLOCR-Lite (National Diet Library, Japan; CPU, ONNX Runtime).

    uv run run_ndl.py JOB [--limit N] [--pages 00012,00040] [--setup]

Small (about 160 MB of models, downloaded on first use) and fast (about 1-2 s per page), with no graphics
card. Made for Japanese printed books and magazines, vertical or horizontal. It gives line boxes and a
confidence for each line. Resumable: pages already in JOB/rows.jsonl are skipped.

The pages are sent to the ndlocr-lite command in batches, so a stopped run loses at most one batch.
"""
from __future__ import annotations

import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _common import (append_row, end_run, load_job, ndl_blocks, page_ids, runner_args, start_run,  # noqa: E402
                     todo_pages)

BATCH = 20
# ndlocr-lite installs its command as the module `cli`; calling it this way needs no PATH lookup.
CLI = [sys.executable, "-c", "import sys; from cli import main; sys.exit(main())"]
TIME_LINE = re.compile(r"Total calculation time[^:]*:\s*([0-9.]+)")


def ocr_folder(src: Path, out: Path) -> tuple[str, float]:
    """Run ndlocr-lite on every image in src. Returns its output text and the seconds it took."""
    t = time.time()
    p = subprocess.run([*CLI, "--sourcedir", str(src), "--output", str(out)], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        tail = "\n".join((p.stderr or p.stdout or "").strip().splitlines()[-8:])
        raise SystemExit(f"ndlocr-lite stopped with an error (exit code {p.returncode}):\n{tail}")
    return (p.stdout or "") + (p.stderr or ""), time.time() - t


def setup() -> None:
    """Load the models once on a small empty image, so the download happens now and not in the first run."""
    from PIL import Image

    with tempfile.TemporaryDirectory() as tmp:
        src, out = Path(tmp) / "src", Path(tmp) / "out"
        src.mkdir()
        Image.new("L", (600, 800), 255).save(src / "blank.png")
        ocr_folder(src, out)
    print("NDLOCR-Lite is ready.")


def main() -> None:
    a = runner_args(__doc__, ["cpu"])
    data = load_job(a.job)
    redo = page_ids(a.pages, data)
    todo = todo_pages(a.job, data, a.limit, redo)
    if not todo and not a.setup:
        print("Nothing to read: every page has a row. Use --pages to read pages again.")
        return

    print("Loading NDLOCR-Lite (downloads about 160 MB of models if they are not on this machine yet) …",
          flush=True)
    if a.setup:
        setup()
        return

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so the finally block runs
    index = start_run(a.job, "ndl", "cpu", {"ndlocr-lite": version("ndlocr-lite")})
    done, outcome = 0, "stopped"
    try:
        for start in range(0, len(todo), BATCH):
            batch = todo[start:start + BATCH]
            with tempfile.TemporaryDirectory() as tmp:
                src, out = Path(tmp) / "src", Path(tmp) / "out"
                src.mkdir()
                rows: dict[str, dict] = {}
                for p in batch:
                    image = Path(a.job) / p["file"]
                    try:
                        shutil.copyfile(image, src / (p["id"] + image.suffix.lower()))
                    except OSError as e:
                        rows[p["id"]] = {"status": "error", "blocks": [], "error": f"{type(e).__name__}: {e}"}
                log, seconds = ocr_folder(src, out) if any(src.iterdir()) else ("", 0.0)
                times = [float(v) for v in TIME_LINE.findall(log)]
                sent = [p for p in batch if p["id"] not in rows]
                share = round(seconds / max(len(sent), 1), 1)
                for k, p in enumerate(sent):
                    xml = out / (p["id"] + ".xml")
                    # the tool reports its own time per page; the rest (loading the models) is shared out
                    took = round(times[k], 1) if len(times) == len(sent) else share
                    if not xml.exists():
                        rows[p["id"]] = {"status": "error", "blocks": [], "seconds": took,
                                         "error": "ndlocr-lite wrote no result for this page"}
                        continue
                    try:
                        blocks = ndl_blocks(xml.read_text(encoding="utf-8"))
                    except Exception as e:  # noqa: BLE001  a broken XML file must not stop the run
                        rows[p["id"]] = {"status": "error", "blocks": [], "seconds": took,
                                         "error": f"could not read the result: {type(e).__name__}: {e}"}
                        continue
                    lines = [ln for b in blocks for ln in b.get("lines", [])]
                    tall = sum(1 for ln in lines if ln["bbox"][3] - ln["bbox"][1] > ln["bbox"][2] - ln["bbox"][0])
                    rows[p["id"]] = {"status": "ok", "blocks": blocks, "seconds": took, "finish_reason": "stop",
                                     "vertical": bool(lines) and tall * 2 > len(lines)}
            for p in batch:
                row = {"page": p["id"], "model": "ndl", "backend": "cpu", "seconds": 0, **rows[p["id"]]}
                append_row(a.job, row)
                done += 1
                chars = sum(len(b.get("text") or "") for b in row.get("blocks", []))
                print(f"{done}/{len(todo)} page {p['id']} ({p['doc']} p.{p['doc_page']}) "
                      f"{row['seconds']}s {chars} chars {row['status']}", flush=True)
        outcome = "finished"
    finally:
        end_run(a.job, index, done, outcome)
    print(f"DONE {done} pages", flush=True)


if __name__ == "__main__":
    main()
