"""Flask web UI for the ATS resume/cover-letter optimizer."""
import os
import re
from datetime import datetime
from pathlib import Path

from flask import (
    Flask, abort, render_template, request, send_from_directory, url_for
)

import ats_engine as engine

APP_ROOT = Path(__file__).parent
OUTPUT_DIR = Path(os.getenv("OUTPUT_DIR", APP_ROOT / "output"))
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

# Dropdown users. Each gets their own folder: OUTPUT_DIR/<lowercase name>/
# Override with e.g. ATS_USERS="Tolu,Chika,Guest,Ada"
USERS = [u.strip() for u in os.getenv("ATS_USERS", "Tolu,Chika,Guest").split(",") if u.strip()]
DEFAULT_USER = USERS[0] if USERS else "Guest"

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024 * 1024  # 16 MB upload cap


def valid_user(name: str) -> str:
    """Only names from the whitelist are accepted (prevents path tricks)."""
    return name if name in USERS else DEFAULT_USER


def user_dir(user: str) -> Path:
    slug = re.sub(r"[^a-z0-9_-]", "_", user.lower())
    d = OUTPUT_DIR / slug
    d.mkdir(parents=True, exist_ok=True)
    return d


def versioned_path(path: Path) -> Path:
    """Append _v2, _v3, ... instead of overwriting a previous application's files."""
    if not path.exists():
        return path
    version = 2
    while True:
        candidate = path.with_stem(f"{path.stem}_v{version}")
        if not candidate.exists():
            return candidate
        version += 1


def _index_context(**extra):
    ctx = {
        "default_key_present": bool(os.getenv("ANTHROPIC_API_KEY")),
        "default_model": engine.MODEL_NAME_DEFAULT,
        "default_min_score": engine.MIN_ACCEPTABLE_ATS_SCORE_DEFAULT,
        "models": engine.MODELS,
        "users": USERS,
        "user": DEFAULT_USER,
    }
    ctx.update(extra)
    return ctx


@app.route("/")
def index():
    return render_template("index.html", **_index_context())


@app.route("/optimize", methods=["POST"])
def optimize():
    user = valid_user((request.form.get("user") or "").strip())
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
            model=model, min_score=min_score, user=user))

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

    ctx = dict(user=user, model=model, users=USERS)
    if not result["ok"]:
        return render_template("result.html", result=result,
                               resume_pdf=None, letter_pdf=None,
                               resume_docx=None, letter_docx=None,
                               render_error=None, **ctx)

    # Render + save both formats into this user's own folder, with versioned
    # filenames. PDF and DOCX are guarded separately so one failing still
    # delivers the other.
    out = user_dir(user)
    company = result["company_name"]
    resume_pdf = letter_pdf = resume_docx = letter_docx = None
    errors = []

    try:
        rp = versioned_path(out / f"Resume_{company}.pdf")
        lp = versioned_path(out / f"CoverLetter_{company}.pdf")
        rp.write_bytes(engine.render_pdf_bytes(result["res_html"]))
        lp.write_bytes(engine.render_pdf_bytes(result["let_html"]))
        resume_pdf, letter_pdf = rp.name, lp.name
    except Exception as e:  # noqa: BLE001
        errors.append(f"PDF: {e}")

    try:
        rd = versioned_path(out / f"Resume_{company}.docx")
        ld = versioned_path(out / f"CoverLetter_{company}.docx")
        rd.write_bytes(engine.render_docx_bytes(result["res_html"]))
        ld.write_bytes(engine.render_docx_bytes(result["let_html"]))
        resume_docx, letter_docx = rd.name, ld.name
    except Exception as e:  # noqa: BLE001
        errors.append(f"Word: {e}")

    return render_template("result.html", result=result,
                           resume_pdf=resume_pdf, letter_pdf=letter_pdf,
                           resume_docx=resume_docx, letter_docx=letter_docx,
                           render_error=" | ".join(errors) if errors else None, **ctx)


@app.route("/files")
def files():
    """List a user's saved documents, newest first."""
    user = valid_user(request.args.get("user", ""))
    items = []
    for f in sorted(user_dir(user).iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if f.is_file() and f.suffix.lower() in (".pdf", ".docx"):
            st = f.stat()
            items.append({
                "name": f.name,
                "ext": f.suffix.lower().lstrip("."),
                "kind": "Cover letter" if f.name.startswith("CoverLetter_") else "Resume",
                "size_kb": max(1, round(st.st_size / 1024)),
                "when": datetime.fromtimestamp(st.st_mtime).strftime("%b %d, %Y %H:%M"),
            })
    return render_template("files.html", user=user, users=USERS, items=items)


@app.route("/download/<user>/<path:filename>")
def download(user, filename):
    if user not in USERS:
        abort(404)
    return send_from_directory(user_dir(user), filename, as_attachment=True)


@app.route("/view/<user>/<path:filename>")
def view_file(user, filename):
    if user not in USERS:
        abort(404)
    return send_from_directory(user_dir(user), filename, as_attachment=False)


@app.route("/healthz")
def healthz():
    return {"status": "ok"}


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "8080")), debug=False)
