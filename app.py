"""Flask web UI for the ATS resume/cover-letter optimizer."""
import os

from flask import Flask, render_template, request

import ats_engine as engine

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB upload cap


def _index_context(**extra):
    ctx = {
        "default_key_present": bool(os.getenv("ANTHROPIC_API_KEY")),
        "default_model": engine.MODEL_NAME_DEFAULT,
        "default_min_score": engine.MIN_ACCEPTABLE_ATS_SCORE_DEFAULT,
        "models": engine.MODELS,
    }
    ctx.update(extra)
    return ctx


@app.route("/")
def index():
    return render_template("index.html", **_index_context())


@app.route("/optimize", methods=["POST"])
def optimize():
    job_description = (request.form.get("job_description") or "").strip()
    resume_text = (request.form.get("resume_text") or "").strip()
    # "custom" in the dropdown means use the free-text model field.
    model = (request.form.get("model") or engine.MODEL_NAME_DEFAULT).strip()
    if model == "custom":
        model = (request.form.get("custom_model") or "").strip() or engine.MODEL_NAME_DEFAULT
    api_key = (request.form.get("api_key") or "").strip() or os.getenv("ANTHROPIC_API_KEY", "")
    test_mode = request.form.get("test_mode") == "on"

    try:
        min_score = int(request.form.get("min_score") or engine.MIN_ACCEPTABLE_ATS_SCORE_DEFAULT)
    except ValueError:
        min_score = engine.MIN_ACCEPTABLE_ATS_SCORE_DEFAULT

    def back_to_form(error):
        return render_template("index.html", **_index_context(
            error=error, job_description=job_description, resume_text=resume_text,
            model=model, min_score=min_score))

    # An uploaded PDF takes precedence over pasted resume text.
    upload = request.files.get("resume_pdf")
    if upload and upload.filename:
        try:
            resume_text = engine.extract_resume_text(upload.read())
        except Exception as e:  # noqa: BLE001
            return back_to_form(str(e))

    # Validate (test mode is allowed to run with empty inputs so the UI is demoable).
    if not test_mode:
        missing = []
        if not job_description:
            missing.append("a job description")
        if not resume_text:
            missing.append("a resume (upload a PDF or paste text)")
        if not api_key:
            missing.append("an API key (set ANTHROPIC_API_KEY or paste one)")
        if missing:
            return back_to_form("Please provide " + ", ".join(missing) + ".")

    result = engine.run_optimization(
        job_description, resume_text, api_key=api_key,
        model=model, min_score=min_score, test_mode=test_mode,
    )

    return render_template("result.html", result=result, model=model)


@app.route("/healthz")
def healthz():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")), debug=False)
