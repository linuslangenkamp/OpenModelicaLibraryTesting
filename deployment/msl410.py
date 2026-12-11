#!/usr/bin/env python3
"""Run MSL 4.1.0 with tool defaults through the existing deployment harness."""

import argparse
from collections import Counter
import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import time

import compare


def summarize(name):
    models = {model: data for (library, model), data in compare.model_results(name).items()
              if library == "Modelica_4.1.0"}
    if not models:
        raise ValueError(f"no MSL results found for {name}; check the run log")
    counts = Counter()
    for data in models.values():
        counts["models"] += 1
        counts["simulated"] += data["simulates"] == "yes"
        counts["verified"] += data["verifies"] == "yes"
        counts["build_or_simulation_failures"] += data["simulates"] != "yes"
        counts["reference_differences"] += data["verifies"] == "no"
        counts["without_reference"] += data["verifies"] == "no reference"
        counts["verification_incomplete"] += data["verifies"] in ("not completed", "invalid (zero variables)")
    destination = compare.RESULTS / name
    compare.save(destination / "summary.json", {"counts": dict(counts), "models": models})
    fields = ["model", *next(iter(models.values()))]
    for filename, rows in (("models.csv", models.items()),
                           ("failures.csv", ((m, d) for m, d in models.items()
                                             if d["simulates"] != "yes" or d["verifies"] not in ("yes", "no reference")))):
        with (destination / filename).open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            writer.writerows({"model": model, **data} for model, data in rows)
    text = "\n".join([f"MSL 4.1.0: {name}", *(f"{key}: {value}" for key, value in counts.items()),
                      f"Results: {destination}", f"Failure details: {destination / 'failures.csv'}"])
    (destination / "summary.txt").write_text(text + "\n")
    print(text)
    return int(bool(counts["build_or_simulation_failures"] or counts["reference_differences"]
                    or counts["verification_incomplete"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", type=compare.identifier, help="saved result name")
    parser.add_argument("--jobs", type=compare.jobs, default=2)
    parser.add_argument("--omc", type=Path, default=compare.ROOT.parent / "OpenModelica/build_cmake/install_cmake/bin/omc")
    parser.add_argument("--venv", type=Path, default=Path(os.environ.get("OMLIB_VENV", sys.prefix)))
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--summary-only", action="store_true")
    parser.add_argument("--check", action="store_true", help="check setup without running models")
    args = parser.parse_args()
    if (args.resume or args.summary_only) and not args.name:
        parser.error("--resume and --summary-only require --name")
    name = args.name or time.strftime("msl410-defaults-%Y%m%dT%H%M%SZ", time.gmtime())
    if args.summary_only:
        return summarize(name)

    python = args.venv.resolve() / "bin/python"
    subprocess.run([python, "-c", "import OMPython, joblib, simplejson, psutil, monotonic, natsort"], check=True, timeout=30)
    entries = compare.select_config(argparse.Namespace(config=compare.ROOT / "configs/conf.json", library=["Modelica:4.1.0"]))
    for entry in entries:
        entry.pop("optlevel", None)
        # A nonempty command list suppresses test.py's matching/index-reduction overrides.
        entry["customCommands"] = ["getVersion()"]
    references = list(compare.reference_paths(entries))
    if not references or any(not (path / "Modelica").is_dir() for path in references):
        raise ValueError("MSL reference files are missing; run deployment/setup.sh first")
    omc = args.omc.resolve()
    if omc.is_dir():
        omc /= "omc" if (omc / "omc").is_file() else "bin/omc"
    version = compare.output([omc, "--version"])
    print(f"Compiler: {omc}\nVersion: {version}\nReferences: {references[0]}\nPython: {python}", flush=True)
    if args.check:
        print("Setup ready. No solver, backend, optimization, or tolerance overrides will be added.")
        return 0

    run_dir = compare.STATE / "runs" / name
    if run_dir.exists() and not args.resume:
        raise ValueError(f"run {name} already exists; choose another --name or use --resume")
    run_dir.mkdir(parents=True, exist_ok=True)
    config = run_dir / "requested-config.json"
    config.write_text(json.dumps(entries, indent=2) + "\n")
    compare.save(run_dir / "runner.json", {"omc": str(omc), "version": version,
                 "python": str(python), "harness_revision": compare.output(["git", "-C", compare.ROOT, "rev-parse", "HEAD"])})
    os.environ["OMLIB_VENV"] = str(args.venv.resolve())
    common = ["--config", config, "--library", "Modelica", "--version", "4.1.0", "--name", name, "--omc", omc]
    command = ["bash", compare.DEPLOYMENT / "run.sh", "master", *common,
               "--jobs", str(args.jobs), "--work-dir", compare.STATE / "work" / name, "--require-references"]
    command += ["--resume"] if args.resume else ["--force"]
    error = None
    try:
        compare.run(command, run_dir / "driver.log", 24 * 3600)
    except RuntimeError as exc:
        error = exc
    result = summarize(name)
    if error:
        raise error
    compare.run(["bash", compare.DEPLOYMENT / "run.sh", "report", *common], run_dir / "report.log", 600)
    print(f"HTML: {compare.RESULTS / name / 'Modelica_4.1.0/Modelica_4.1.0.html'}")
    return result


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
