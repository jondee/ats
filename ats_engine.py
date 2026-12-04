"""
Core ATS optimization engine.

Refactored from the original CLI script so it can be driven by a web layer:
no stdin prompts, no fixed file paths, no print statements. Everything is a
function that takes inputs and returns data.
"""
import io
import re

import anthropic
import pypdf
from weasyprint import HTML
from bs4 import BeautifulSoup, NavigableString, Tag
from docx import Document
from docx.shared import Pt, Inches
from docx.oxml.ns import qn
from docx.oxml import OxmlElement

# ---------------------------------------------------------------------------
# Defaults (overridable from the web form / environment)
# ---------------------------------------------------------------------------
MODEL_NAME_DEFAULT = "claude-sonnet-5-5"

# Models offered in the UI dropdown. Rates are USD per million tokens (standard,
# global routing). "long_*" applies when one request's input exceeds
# long_threshold tokens (Haiku 5.5 only). Verify against
# https://platform.claude.com/docs/en/about-claude/pricing - they change.
MODELS = [
    {"id": "claude-sonnet-5-5", "label": "Claude Sonnet 5.5", "tag": "Recommended",
     "blurb": "Best balance of quality, speed and cost for rewriting resumes.",
     "in": 2.00, "out": 10.00},
    {"id": "claude-opus-5-5", "label": "Claude Opus 5.5", "tag": "Highest quality",
     "blurb": "Strongest judgement for senior or highly competitive roles.",
     "in": 4.00, "out": 20.00},
    {"id": "claude-haiku-5-5", "label": "Claude Haiku 5.5", "tag": "Cheapest",
     "blurb": "Fastest and lowest cost. Good for quick drafts.",
     "in": 0.10, "out": 0.50, "long_in": 0.50, "long_out": 2.50, "long_threshold": 100_000},
    {"id": "claude-haiku-4-5-20251001", "label": "Claude Haiku 4.5 (older)", "tag": "Legacy",
     "blurb": "Previous default, kept for comparison.",
     "in": 1.00, "out": 5.00},
]
_MODEL_BY_ID = {m["id"]: m for m in MODELS}
FALLBACK_RATES = (2.00, 10.00)    # used for custom model IDs not in MODELS
MIN_ACCEPTABLE_ATS_SCORE_DEFAULT = 80
MAX_TOKENS = 16000

# Mock response so the UI can be exercised without spending API credits.
MOCK_RESPONSE = """
=== COMPANY_NAME ===
Test_Company
=== RESUME_HTML ===
<html><head><style>body{font-family:Arial;margin:24px}h1{margin:0 0 4px}
.sub{color:#555}h2{border-bottom:1px solid #ccc;padding-bottom:2px;margin:14px 0 6px}
li{margin:2px 0}</style></head><body>
<h1>Candidate Name</h1><div class="sub">Cloud / DevOps Engineer</div>
<h2>Core Competencies</h2><p>AWS IAM, Kubernetes (RKE2, GKE), Terraform, GitLab CI, ArgoCD, SOC2, NIST 800-53</p>
<h2>Experience</h2><ul>
<li>Built and operated multi cluster Kubernetes environments serving 40 plus services.</li>
<li>Reduced deployment lead time from 2 days to under 30 minutes with GitLab and ArgoCD.</li>
</ul></body></html>
=== LETTER_HTML ===
<html><head><style>body{font-family:Arial;margin:24px;line-height:1.5}</style></head><body>
<p>Dear Hiring Manager,</p>
<p>This is mock cover letter content generated in test mode. No API call was made.</p>
<p>Sincerely,<br>Candidate Name</p></body></html>
=== COMPANY_RESEARCH ===
1. Uses AWS as primary cloud provider.
2. Values SOC2 and NIST 800-53 compliance experience.
3. Recruiter emphasis on hands on IAM policy work.
=== GAP_ANALYSIS ===
1. Missing 'AWS IAM' expertise.
2. Missing 'NIST 800-53' deep dive.
3. Missing 'SOC2' audit experience.
=== RED_FLAGS ===
1. No red flags found in mock data.
=== ATS_SCORE ===
92
=== ANALYSIS_HIGHLIGHTS ===
1. This is mock data. No real changes were made.
"""


# ---------------------------------------------------------------------------
# Input parsing
# ---------------------------------------------------------------------------
def extract_resume_text(pdf_bytes: bytes) -> str:
    """Extract text from an uploaded resume PDF (in-memory, no disk write)."""
    reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
    pages = [page.extract_text() or "" for page in reader.pages]
    text = "\n".join(pages).strip()
    if not text:
        raise ValueError(
            "No extractable text in the uploaded PDF (it may be a scanned or "
            "image-only file). Paste the resume text instead."
        )
    return text


def clean_html(html_str: str) -> str:
    """Strip markdown fences and any stray text before the real HTML tag."""
    html_str = re.sub(r'^```(?:html)?\s*', '', html_str.strip(), flags=re.IGNORECASE)
    html_str = re.sub(r'\s*```$', '', html_str)
    match = re.search(r'(<!DOCTYPE\s+html|<html)', html_str, re.IGNORECASE)
    if match:
        return html_str[match.start():]
    return html_str


def clean_filename_piece(raw: str) -> str:
    """Sanitize a string for use in a filename, collapsing repeated underscores."""
    cleaned = re.sub(r'[^A-Za-z0-9_-]', '_', raw)
    cleaned = re.sub(r'_+', '_', cleaned)
    return cleaned.strip('_') or "Unknown_Company"


# ---------------------------------------------------------------------------
# Prompt building
# ---------------------------------------------------------------------------
def build_prompt(job_description: str, resume_text: str) -> str:
    return f"""You are acting as a top technical recruiter AND an ATS-optimization expert
(functioning like Jobscan) for the company that posted the job description below.

STEP 1 - RESEARCH
Use web search to find: the company's actual tech stack/tools, the specific skills and
certifications they emphasize, and what a recruiter at THIS company would want to see in
a resume for THIS role. Ground your rewrite in this research, not generic best practices.

STEP 2 - GAP ANALYSIS (Jobscan-style)
Compare the master resume against the job description. Identify every missing keyword,
tool, skill, and qualification. Also flag any non-keyword red flags a recruiter would
notice (unexplained gaps, inconsistent dates, vague/unquantified bullets, wrong seniority
framing, formatting issues, etc.).

STEP 3 - REWRITE THE RESUME
- Rewrite bullet points so they are SPECIFIC, quantified where possible, and use the
  actual terminology from the job description and your company research, not generic
  filler phrasing ("responsible for," "worked on," etc.).
- Every bullet should map to something the JD or your research says this employer cares
  about. Aim for a 100/100 keyword/skill match against the job description.
- Do NOT use semicolons or dashes anywhere in work history bullets. Use plain periods or
  commas only.
- For any certification the candidate does not currently hold that cannot realistically
  be earned within 24-48 hours, label it "(In Progress)" rather than removing it or
  claiming it's complete.
- Keep formatting tight: minimal vertical spacing/margins, no wasted whitespace, clean
  single-page-friendly HTML/CSS.
- Total resume word count MUST be under 800 words.

STEP 4 - REWRITE THE COVER LETTER
- Tailor it specifically to this company and role using your research.
- Under 200 words total.
- No semicolons or dashes.

STEP 5 - SELF-CHECK
Before finalizing, re-check the resume against the job description and your company
research. Fix any remaining generic phrasing, missing keywords, or inconsistencies.
Give an honest 0-100 match score. Do not inflate it if gaps remain.

OUTPUT FORMAT - EXACTLY these sections, IN THIS ORDER, no commentary outside them. Put
the resume and cover letter FIRST so they are never cut off, even if you run low on
output budget. Keep COMPANY_RESEARCH, GAP_ANALYSIS, RED_FLAGS, and ANALYSIS_HIGHLIGHTS
SHORT (a few bullets each, no long paragraphs) so most of your output budget goes to the
actual resume and cover letter content:

=== COMPANY_NAME ===
<short company name, safe for use in a filename, underscores instead of spaces>
=== RESUME_HTML ===
<complete, valid HTML document for the rewritten resume, under 800 words, tight spacing,
no semicolons or dashes in bullets>
=== LETTER_HTML ===
<complete, valid HTML document for the rewritten cover letter, under 200 words, no
semicolons or dashes>
=== COMPANY_RESEARCH ===
<3-5 short bullet points: key tools/tech stack and skills this company actually uses/wants>
=== GAP_ANALYSIS ===
<numbered list of gaps found BEFORE rewriting, vs. the job description, brief>
=== RED_FLAGS ===
<numbered list of any other resume red flags a recruiter would notice, or "None found">
=== ATS_SCORE ===
<integer 0-100, honest match score of the FINAL rewritten resume vs. the job description>
=== ANALYSIS_HIGHLIGHTS ===
<short bullet list: exactly what was changed/fixed in the resume and cover letter>

JOB DESCRIPTION:
{job_description}

MASTER RESUME:
{resume_text}
"""


def build_retry_message(gap_analysis: str, ats_score: int) -> str:
    return f"""Your own gap analysis and self-reported ATS score ({ats_score}/100) show room
for improvement. Here is the gap analysis you gave:

{gap_analysis}

Revise the resume and cover letter again to close as many of these gaps as possible,
still following every rule above (no semicolons/dashes, word limits, "(In Progress)"
labeling). Output the full response again in the exact same section format.
"""


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------
def parse_response(text: str) -> dict:
    """Parse the model's structured text response into a dict. Check ['ok']."""
    ok = True

    def extract(pattern, group=1, flags=re.DOTALL, required=True):
        nonlocal ok
        m = re.search(pattern, text, flags)
        if not m:
            if required:
                ok = False
            return None
        return m.group(group).strip()

    company_raw = extract(r'=== COMPANY_NAME ===(.*?)=== RESUME_HTML ===')
    res_raw = extract(r'=== RESUME_HTML ===(.*?)=== LETTER_HTML ===')
    let_raw = extract(r'=== LETTER_HTML ===(.*?)=== COMPANY_RESEARCH ===')
    research = extract(r'=== COMPANY_RESEARCH ===(.*?)=== GAP_ANALYSIS ===', required=False) or ""
    gap = extract(r'=== GAP_ANALYSIS ===(.*?)=== RED_FLAGS ===', required=False) or ""
    red_flags = extract(r'=== RED_FLAGS ===(.*?)=== ATS_SCORE ===', required=False) or ""
    highlights = extract(r'=== ANALYSIS_HIGHLIGHTS ===(.*)$', required=False) or ""

    score_match = re.search(r'=== ATS_SCORE ===\s*(\d+)', text)
    ats_score = int(score_match.group(1)) if score_match else None
    if ats_score is None or res_raw is None or let_raw is None or company_raw is None:
        ok = False

    return {
        "ok": ok,
        "company_name": clean_filename_piece(company_raw) if company_raw else None,
        "res_html": clean_html(res_raw) if res_raw else None,
        "let_html": clean_html(let_raw) if let_raw else None,
        "research": research,
        "gap": gap,
        "red_flags": red_flags,
        "highlights": highlights,
        "ats_score": ats_score,
    }


# ---------------------------------------------------------------------------
# PDF rendering
# ---------------------------------------------------------------------------
def render_pdf_bytes(html_str: str) -> bytes:
    """Render an HTML string to PDF bytes (no disk dependency)."""
    return HTML(string=html_str).write_pdf()


# ---------------------------------------------------------------------------
# DOCX rendering (HTML -> Word, reusing the same model output as the PDF)
# ---------------------------------------------------------------------------
_HEADING_PT = {"h1": 16, "h2": 12, "h3": 11, "h4": 10.5}
_CONTAINER_TAGS = {"div", "section", "header", "footer", "article", "main", "body", "html"}


def _bottom_border(paragraph):
    """Give a paragraph a thin bottom rule (used for section headers)."""
    pPr = paragraph._p.get_or_add_pPr()
    pbdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    for key, val in (("w:val", "single"), ("w:sz", "6"), ("w:space", "2"), ("w:color", "BBBBBB")):
        bottom.set(qn(key), val)
    pbdr.append(bottom)
    pPr.append(pbdr)


def _add_inline(paragraph, node, bold=False, italic=False):
    """Add inline text/formatting from an HTML node to a Word paragraph."""
    if isinstance(node, NavigableString):
        text = str(node)
        if text.strip() or text == " ":
            run = paragraph.add_run(text)
            if bold:
                run.bold = True
            if italic:
                run.italic = True
        return
    if not isinstance(node, Tag):
        return
    if node.name == "br":
        paragraph.add_run().add_break()
        return
    b = bold or node.name in ("strong", "b")
    i = italic or node.name in ("em", "i")
    for child in node.children:
        _add_inline(paragraph, child, b, i)


def _add_table(el, doc):
    rows = el.find_all("tr")
    if not rows:
        return
    ncols = max((len(r.find_all(["td", "th"])) for r in rows), default=0)
    if ncols == 0:
        return
    table = doc.add_table(rows=0, cols=ncols)
    table.style = "Table Grid"
    for r in rows:
        cells = r.find_all(["td", "th"])
        row_cells = table.add_row().cells
        for idx, c in enumerate(cells):
            if idx < ncols:
                row_cells[idx].text = c.get_text(" ", strip=True)


def _walk(container, doc):
    for el in container.children:
        if isinstance(el, NavigableString):
            if str(el).strip():
                _add_inline(doc.add_paragraph(), el)
            continue
        if not isinstance(el, Tag):
            continue
        name = (el.name or "").lower()
        if name in _HEADING_PT:
            p = doc.add_paragraph()
            _add_inline(p, el)
            for run in p.runs:
                run.bold = True
                run.font.size = Pt(_HEADING_PT[name])
            p.paragraph_format.space_before = Pt(8 if name in ("h2", "h3") else 0)
            p.paragraph_format.space_after = Pt(2)
            if name == "h2":
                _bottom_border(p)
        elif name == "p":
            _add_inline(doc.add_paragraph(), el)
        elif name in ("ul", "ol"):
            style = "List Bullet" if name == "ul" else "List Number"
            for li in el.find_all("li", recursive=False):
                _add_inline(doc.add_paragraph(style=style), li)
        elif name == "table":
            _add_table(el, doc)
        elif name in _CONTAINER_TAGS:
            _walk(el, doc)
        else:
            if el.get_text(strip=True):
                _add_inline(doc.add_paragraph(), el)


def render_docx_bytes(html_str: str) -> bytes:
    """
    Convert the resume/cover-letter HTML to a Word document.

    CSS layout from the HTML is intentionally dropped: ATS parsers read plain,
    linearly-structured Word files best, so we keep headings, bullet lists,
    bold/italic, and simple tables, on a US Letter page with tight margins.
    """
    soup = BeautifulSoup(html_str, "html.parser")
    for tag in soup(["style", "script", "head"]):
        tag.decompose()
    root = soup.body or soup

    doc = Document()
    for section in doc.sections:
        section.page_width = Inches(8.5)
        section.page_height = Inches(11)
        section.top_margin = Inches(0.6)
        section.bottom_margin = Inches(0.6)
        section.left_margin = Inches(0.7)
        section.right_margin = Inches(0.7)

    normal = doc.styles["Normal"]
    normal.font.name = "Calibri"
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(4)
    normal.paragraph_format.line_spacing = 1.05

    _walk(root, doc)

    bio = io.BytesIO()
    doc.save(bio)
    return bio.getvalue()


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def _extract_text(response) -> str:
    return "".join(block.text for block in response.content if hasattr(block, "text"))


def run_optimization(
    job_description: str,
    resume_text: str,
    api_key: str = "",
    model: str = MODEL_NAME_DEFAULT,
    min_score: int = MIN_ACCEPTABLE_ATS_SCORE_DEFAULT,
    test_mode: bool = False,
) -> dict:
    """
    Run the full optimization. Returns a result dict:
      ok, error, raw_text, retried, input_tokens, output_tokens, cost,
      plus all parsed fields (company_name, ats_score, res_html, let_html,
      research, gap, red_flags, highlights).
    """
    input_tokens = output_tokens = 0
    total_cost = 0.0
    retried = False

    if test_mode:
        parsed = parse_response(MOCK_RESPONSE)
        parsed.update({
            "error": None, "raw_text": MOCK_RESPONSE, "retried": False,
            "input_tokens": 0, "output_tokens": 0, "cost": 0.0, "test_mode": True,
        })
        return parsed

    if not api_key:
        return {"ok": False, "error": "No API key provided.", "raw_text": "",
                "retried": False, "input_tokens": 0, "output_tokens": 0,
                "cost": 0.0, "test_mode": False}

    client = anthropic.Anthropic(api_key=api_key)
    prompt = build_prompt(job_description, resume_text)
    tools = [{"type": "web_search_20250305", "name": "web_search"}]

    try:
        response = client.messages.create(
            model=model,
            max_tokens=MAX_TOKENS,
            messages=[{"role": "user", "content": prompt}],
            tools=tools,
        )
    except Exception as e:  # noqa: BLE001 - surface any API error to the UI
        return {"ok": False, "error": f"API error: {e}", "raw_text": "",
                "retried": False, "input_tokens": 0, "output_tokens": 0,
                "cost": 0.0, "test_mode": False}

    input_tokens += response.usage.input_tokens
    output_tokens += response.usage.output_tokens
    total_cost += _cost(model, response.usage.input_tokens, response.usage.output_tokens)
    text = _extract_text(response)

    if not text.strip():
        return {"ok": False, "error": "The API returned an empty response.",
                "raw_text": "", "retried": False,
                "input_tokens": input_tokens, "output_tokens": output_tokens,
                "cost": total_cost, "test_mode": False}

    parsed = parse_response(text)

    # One automatic retry if the self-reported score is below threshold.
    if parsed["ok"] and parsed["ats_score"] is not None and parsed["ats_score"] < min_score:
        try:
            retry = client.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                messages=[
                    {"role": "user", "content": prompt},
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": build_retry_message(parsed["gap"], parsed["ats_score"])},
                ],
                tools=tools,
            )
            input_tokens += retry.usage.input_tokens
            output_tokens += retry.usage.output_tokens
            total_cost += _cost(model, retry.usage.input_tokens, retry.usage.output_tokens)
            retry_text = _extract_text(retry)
            if retry_text.strip():
                text = retry_text
                parsed = parse_response(text)
                retried = True
        except Exception:  # noqa: BLE001 - keep first-pass result on retry failure
            pass

    parsed.update({
        "error": None if parsed["ok"] else "The response did not match the expected format.",
        "raw_text": text,
        "retried": retried,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost": total_cost,
        "test_mode": False,
    })
    return parsed


def _cost(model: str, input_tokens: int, output_tokens: int) -> float:
    m = _MODEL_BY_ID.get(model)
    if m is None:
        rin, rout = FALLBACK_RATES
    elif input_tokens > m.get("long_threshold", float("inf")):
        rin, rout = m["long_in"], m["long_out"]
    else:
        rin, rout = m["in"], m["out"]
    return (input_tokens / 1_000_000) * rin + (output_tokens / 1_000_000) * rout
