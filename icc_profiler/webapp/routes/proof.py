"""Profile proof: target colors printed through the profile (profile_proof.py)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException, UploadFile

from icc_profiler import profile_proof
from icc_profiler.errors import PipelineError
from icc_profiler.webapp.common import job_dir, load_config, redirect_to_job, require_idle
from icc_profiler.webapp.routes.chart import pdf_response, preview_png

router = APIRouter()


@router.post("/jobs/{job_name}/proof/generate")
def generate_proof(job_name: str):
    config = load_config(job_name)
    try:
        require_idle(job_name)
        count = profile_proof.generate(job_dir(job_name), config)
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    return redirect_to_job(
        job_name, True, f"Profile proof ready: {count} colors converted through the profile. Print it like the chart."
    )


@router.get("/jobs/{job_name}/proof/preview/{filename}")
def proof_preview(job_name: str, filename: str):
    pages = {p.name: p for p in profile_proof.chart_tiffs(job_dir(job_name))}
    if filename not in pages:
        raise HTTPException(404, "Chart image not found")
    return preview_png(pages[filename])


@router.get("/jobs/{job_name}/proof/download.pdf")
def proof_pdf(job_name: str):
    pages = profile_proof.chart_tiffs(job_dir(job_name))
    if not pages:
        raise HTTPException(404, "No profile proof made yet for this job")
    return pdf_response(pages, f"{job_name}_profile_proof.pdf")


@router.post("/jobs/{job_name}/proof/upload")
async def upload_proof(job_name: str, file: UploadFile):
    config = load_config(job_name)
    jd = job_dir(job_name)
    try:
        require_idle(job_name)
        profile_proof.save_export(jd, config, await file.read(), Path(file.filename or "").suffix)
        summary = profile_proof.evaluate(jd, config)
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    return redirect_to_job(job_name, True, _summary_text(summary))


@router.post("/jobs/{job_name}/proof/compare")
def compare_proof(job_name: str):
    """Compare the stored readings again, e.g. after a fix to the comparison."""
    config = load_config(job_name)
    try:
        require_idle(job_name)
        summary = profile_proof.evaluate(job_dir(job_name), config)
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    return redirect_to_job(job_name, True, _summary_text(summary))


def _summary_text(summary: dict) -> str:
    inside = summary["in_gamut"]
    text = "Profile proof compared."
    if inside:
        text += f" In gamut: average ΔE {inside['average']:.2f}, largest {inside['maximum']:.2f} ({inside['count']} colors)."
    return text
