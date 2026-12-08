# ATS Resume Optimizer

Web UI wrapper around the resume/cover-letter tailoring script. Paste a job
posting and a resume, and it uses Claude (with web search) to research the
company, run a Jobscan-style gap analysis, and rewrite both documents. Results
are displayed as temporary in-browser previews; generated files are not saved.

<img width="904" height="738" alt="image" src="https://github.com/user-attachments/assets/f35dc8d0-f469-47d5-be0c-69b8d79a988d" />

## Run with Docker

```bash
cp .env.example .env        # then put your real key in .env
docker compose up --build
```

Open http://localhost:8080

## Run without Docker

```bash
pip install -r requirements.txt        # needs Pango/Cairo installed for WeasyPrint
export ANTHROPIC_API_KEY=sk-ant-...
python app.py                          # http://localhost:8080
```

## Models

The Model dropdown lists Claude Sonnet 5.5 (default), Opus 5.5, Haiku 5.5 and
the older Haiku 4.5, plus a "Custom model ID" option. Edit `MODELS` in
`ats_engine.py` to add models or update per-million-token prices used for the
cost estimate.

## Notes

- **Test mode** (checkbox on the form) returns mock output, makes no API call,
  and costs nothing. Use it to check the UI end to end.
- The API key can come from the `ANTHROPIC_API_KEY` environment variable or be
  pasted into the form. The form value is used only for that request.
- A real run does web search plus up to one automatic retry when the self-scored
  match is below the threshold, so it can take a minute or two.
- Resume upload accepts text-based PDFs only. Scanned/image PDFs have no
  extractable text; paste the text instead.
- Resume and cover-letter previews are returned in the result page only. The
  application does not create or retain PDF, DOCX, or other output files.
