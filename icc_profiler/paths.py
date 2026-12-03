"""Where the jobs live.

The source checkout and the portable build (dist/ICC_Profiler_Portable,
see scripts/build_portable.py) share one jobs folder: the portable one, once
it exists. A job made or changed with start_profiler.bat / start_profiler.sh
is then also in the portable folder, and copying that folder to a USB drive
takes every job along. The shared/ folder next to it (IT8 reference files)
goes with it.

Without a portable build yet, the source uses its own jobs/ folder;
build_portable.py copies those jobs into the portable folder when it is
first made. ICC_PROFILER_JOBS_ROOT overrides both (the portable launchers
set it to their own jobs folder, the tests to a scratch folder).
"""
from __future__ import annotations

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
PORTABLE_DIR = PROJECT_ROOT / "dist" / "ICC_Profiler_Portable"


def default_jobs_root() -> Path:
    env = os.environ.get("ICC_PROFILER_JOBS_ROOT")
    if env:
        return Path(env).resolve()
    portable_jobs = PORTABLE_DIR / "jobs"
    if portable_jobs.is_dir():
        return portable_jobs.resolve()
    return (PROJECT_ROOT / "jobs").resolve()
