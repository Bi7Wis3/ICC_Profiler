"""Print with the profile: convert artwork to the printer's CMYK (artwork.py)."""
from __future__ import annotations

from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from icc_profiler import artwork
from icc_profiler.errors import PipelineError
from icc_profiler.webapp.common import job_dir, load_config, redirect_to_job, require_idle

router = APIRouter()


@router.post("/jobs/{job_name}/artwork/convert")
async def convert_artwork(
    job_name: str,
    file: UploadFile,
    dpi: int = Form(artwork.DEFAULT_DPI),
    keep_cmyk: bool = Form(False),
):
    config = load_config(job_name)
    data = await file.read()
    try:
        require_idle(job_name)
        # Runs in a worker thread: a big PDF takes a while to render.
        from starlette.concurrency import run_in_threadpool

        pdf = await run_in_threadpool(
            artwork.convert, job_dir(job_name), config, data, file.filename or "artwork", dpi, keep_cmyk
        )
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    return redirect_to_job(
        job_name, True, f"{pdf.name} is ready. Print it like the chart: same driver settings, no color management."
    )


@router.get("/jobs/{job_name}/artwork/file/{filename}")
def artwork_file(job_name: str, filename: str):
    path = artwork.output_path(job_dir(job_name), filename)
    if path is None:
        raise HTTPException(404, "File not found")
    return FileResponse(path, media_type="application/pdf", filename=path.name)


@router.post("/jobs/{job_name}/artwork/delete/{filename}")
def delete_artwork(job_name: str, filename: str):
    try:
        artwork.delete(job_dir(job_name), filename)
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    return redirect_to_job(job_name, True, f"Deleted {filename}.")
