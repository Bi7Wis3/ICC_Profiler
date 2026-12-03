from icc_profiler import paths


def test_jobs_root_prefers_env_then_portable_then_project(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(paths, "PORTABLE_DIR", tmp_path / "dist" / "ICC_Profiler_Portable")
    monkeypatch.delenv("ICC_PROFILER_JOBS_ROOT", raising=False)
    assert paths.default_jobs_root() == (tmp_path / "jobs").resolve()

    (tmp_path / "dist" / "ICC_Profiler_Portable" / "jobs").mkdir(parents=True)
    assert paths.default_jobs_root() == (tmp_path / "dist" / "ICC_Profiler_Portable" / "jobs").resolve()

    monkeypatch.setenv("ICC_PROFILER_JOBS_ROOT", str(tmp_path / "elsewhere"))
    assert paths.default_jobs_root() == (tmp_path / "elsewhere").resolve()
