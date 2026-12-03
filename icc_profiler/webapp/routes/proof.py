"""Profile proof: target colors printed through the profile (profile_proof.py)."""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from icc_profiler import profile_proof, rip_proof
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


# -- Lab/sRGB proof: the same colors printed through the RIP (rip_proof.py) --------


@router.post("/jobs/{job_name}/proof/rip/make")
def make_rip_proof(job_name: str):
    config = load_config(job_name)
    try:
        require_idle(job_name)
        count = rip_proof.make(job_dir(job_name), config)
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    return redirect_to_job(
        job_name, True,
        f"Lab and sRGB proof ready: the same {count} colors as the profile proof. Print one through the RIP, "
        "once with the profile and once without.",
    )


@router.get("/jobs/{job_name}/proof/rip/file/{filename}")
def rip_proof_file(job_name: str, filename: str):
    jd = job_dir(job_name)
    config = load_config(job_name)
    for kind in rip_proof.KINDS:
        path = rip_proof.pdf_path(jd, config, kind)
        if path.name == filename and path.is_file():
            return FileResponse(path, media_type="application/pdf", filename=path.name)
    raise HTTPException(404, "File not found")


@router.get("/jobs/{job_name}/proof/rip/preview/{filename}")
def rip_proof_preview(job_name: str, filename: str):
    for path in rip_proof.files(job_dir(job_name), "srgb"):
        if path.name == filename:
            return preview_png(path)
    raise HTTPException(404, "File not found")


@router.post("/jobs/{job_name}/proof/rip/upload")
async def upload_rip_proof(job_name: str, file: UploadFile, run: str = Form(...), kind: str = Form(...)):
    config = load_config(job_name)
    jd = job_dir(job_name)
    try:
        require_idle(job_name)
        rip_proof.save_export(jd, config, run, kind, await file.read(), Path(file.filename or "").suffix)
        summary = rip_proof.evaluate(jd, config, run)
    except PipelineError as exc:
        return redirect_to_job(job_name, False, str(exc))
    inside = summary["in_gamut"]
    text = f"Print {rip_proof.RUNS[run]} compared."
    if inside:
        text += f" In gamut: average ΔE {inside['average']:.2f}, largest {inside['maximum']:.2f}."
    return redirect_to_job(job_name, True, text)
