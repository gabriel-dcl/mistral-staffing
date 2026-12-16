"""Generate a standalone interactive HTML review page (`docs/prompts-review.html`)
containing 100% verbatim production system prompts & tool schemas imported live from `backend/`.

Usage:
    uv run python scripts/export_prompts_html.py
"""

from __future__ import annotations

import datetime as dt
import html
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.domains.analytics.qa_agent import (
    LEADERSHIP_SYNTHESIS_PROMPT_V1,
    LEADERSHIP_TOOL_ROUTER_PROMPT,
    LEADERSHIP_TOOLS_SCHEMA,
)
from backend.domains.briefs.agent import BRIEF_PROMPT_V1
from backend.domains.intake.prompts import (
    INTAKE_CATALOG_ROUTER_PROMPT,
    INTAKE_PROMPT_V1,
    INTAKE_V2_EXTRACT_PROMPT,
    INTAKE_V2_PATCH_PROMPT,
)
from backend.domains.intake.responder import RESPONDER_SYSTEM_PROMPT
from backend.domains.intake.skill_search import (
    REPLY_CASUAL_TOOL_SCHEMA,
    SEARCH_JOBS_TOOL_SCHEMA,
    SEARCH_SKILLS_TOOL_SCHEMA,
)
from backend.domains.intake.thread_router import RouterDecision
from backend.domains.staffing.change_agent import CHANGE_OF_PLAN_PROMPT_V1

PROMPTS: list[dict[str, str]] = [
    {
        "id": "t1_router",
        "group": "T1 / T1b / T2 — Unified Topic, Casual & Catalog Router",
        "title": "Step 1 — Unified Topic, Casual-Chat & Catalog Router (T1 + T1b + T2)",
        "const_name": "THREAD_ROUTER_PROMPT (alias INTAKE_CATALOG_ROUTER_PROMPT)",
        "source": "backend/domains/intake/prompts.py & thread_router.py",
        "model": "mistral-small-latest (~0.45–0.7s across T1, T1b, and T2)",
        "mode": "chat.parse -> RouterDecision (staffing_pass_through | staffing_catalog_search | pure_casual_chat)",
        "eval_score": "54/54 T1 · 38/38 T1b · 33/33 T2",
        "text": INTAKE_CATALOG_ROUTER_PROMPT,
    },
    {
        "id": "t1_extract",
        "group": "T1 — Initial Intake",
        "title": "T1 · Step 2 — Structured Intake Extractor (v2 Production)",
        "const_name": "INTAKE_V2_EXTRACT_PROMPT",
        "source": "backend/domains/intake/prompts.py",
        "model": "mistral-large-latest (r=low)",
        "mode": "chat.parse -> LLMIntakeExtraction",
        "eval_score": "54/54 (100%)",
        "text": INTAKE_V2_EXTRACT_PROMPT,
    },
    {
        "id": "t1b_patch",
        "group": "T1b — Multi-Turn Corrections & Offer Q&A",
        "title": "T1b · Step 2 — Surgical Multi-Turn Patcher (v2_patch)",
        "const_name": "INTAKE_V2_PATCH_PROMPT",
        "source": "backend/domains/intake/prompts.py",
        "model": "mistral-large-latest (r=low)",
        "mode": "chat.parse -> LLMCorrectionPatch (order-independent ops)",
        "eval_score": "38/38 (100%)",
        "text": INTAKE_V2_PATCH_PROMPT,
    },
    {
        "id": "responder",
        "group": "UX Sidecar — Natural Thread Responder",
        "title": "Natural Conversational Thread Responder",
        "const_name": "RESPONDER_SYSTEM_PROMPT",
        "source": "backend/domains/intake/responder.py",
        "model": "mistral-small-latest (~450ms)",
        "mode": "chat.complete + Python R3 missing-field guard",
        "eval_score": "100% R3 guarded",
        "text": RESPONDER_SYSTEM_PROMPT,
    },
    {
        "id": "t2_change",
        "group": "T2 — Change of Plan & R7 Cutover",
        "title": "T2 — Post-Staffing Change of Plan & Plan Q&A",
        "const_name": "CHANGE_OF_PLAN_PROMPT_V1",
        "source": "backend/domains/staffing/change_agent.py",
        "model": "mistral-large-latest (r=low)",
        "mode": "chat.parse -> LLMChangeOfPlanExtraction (14 atomic actions)",
        "eval_score": "31/31 (100%)",
        "text": CHANGE_OF_PLAN_PROMPT_V1,
    },
    {
        "id": "t4_briefs",
        "group": "T4 — Cloisonned Briefs (R9)",
        "title": "T4 — External Client, Staff Mission & Handover Brief Writer",
        "const_name": "BRIEF_PROMPT_V1",
        "source": "backend/domains/briefs/agent.py",
        "model": "mistral-large-latest (r=low)",
        "mode": "Layer-1 Python whitelist + chat.parse -> LLMBriefOutput",
        "eval_score": "24/24 (100% · 0% leak)",
        "text": BRIEF_PROMPT_V1,
    },
    {
        "id": "t5_router",
        "group": "T5 — Leadership Analytics Q&A",
        "title": "T5 · Step 1 — Leadership SQL KPI Tool Router",
        "const_name": "LEADERSHIP_TOOL_ROUTER_PROMPT",
        "source": "backend/domains/analytics/qa_agent.py",
        "model": "mistral-large-latest (r=low)",
        "mode": "chat.complete (4 read-only deterministic SQL KPI tools)",
        "eval_score": "16/16 (100%)",
        "text": LEADERSHIP_TOOL_ROUTER_PROMPT,
    },
    {
        "id": "t5_synth",
        "group": "T5 — Leadership Analytics Q&A",
        "title": "T5 · Step 2 — Executive Synthesis & R9 Anti-Flicage",
        "const_name": "LEADERSHIP_SYNTHESIS_PROMPT_V1",
        "source": "backend/domains/analytics/qa_agent.py",
        "model": "mistral-large-latest (r=low)",
        "mode": "chat.parse -> LeadershipQAResult",
        "eval_score": "16/16 (100%)",
        "text": LEADERSHIP_SYNTHESIS_PROMPT_V1,
    },
    {
        "id": "tool_schemas",
        "group": "Tool Schemas (Function Calling)",
        "title": "All Production Mistral Tool & Router Schemas",
        "const_name": "RouterDecision / SEARCH_JOBS / SEARCH_SKILLS / LEADERSHIP_TOOLS_SCHEMA",
        "source": "backend/domains/intake/{thread_router,skill_search}.py & backend/domains/analytics/qa_agent.py",
        "model": "Passed in `response_format` / `tools=[...]`",
        "mode": "Pydantic Structured Output + JSON Function Calling Definitions",
        "eval_score": "1 router schema + 7 tool defs",
        "text": json.dumps(
            {
                "step1_router_schema": RouterDecision.model_json_schema(),
                "catalog_and_casual_tools": [
                    REPLY_CASUAL_TOOL_SCHEMA,
                    SEARCH_JOBS_TOOL_SCHEMA,
                    SEARCH_SKILLS_TOOL_SCHEMA,
                ],
                "leadership_t5_tools": LEADERSHIP_TOOLS_SCHEMA,
            },
            indent=2,
            ensure_ascii=False,
        ),
    },
    {
        "id": "t1_v1_legacy",
        "group": "Archive — Controlled A/B Baseline",
        "title": "T1 v1 (Legacy Static Taxonomy Baseline — Not Used in Prod)",
        "const_name": "INTAKE_PROMPT_V1",
        "source": "backend/domains/intake/prompts.py",
        "model": "A/B eval baseline only",
        "mode": "Static 56-skill taxonomy pasted in prompt",
        "eval_score": "Controlled A/B ref",
        "text": INTAKE_PROMPT_V1,
    },
]


def _est_tokens(text: str) -> int:
    return max(1, round(len(text) / 4))


def build_html() -> str:
    now_str = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    total_prod_tokens = sum(_est_tokens(p["text"]) for p in PROMPTS if p["id"] not in ("t1_v1_legacy", "tool_schemas"))

    nav_items = []
    cards = []
    for idx, p in enumerate(PROMPTS, start=1):
        toks = _est_tokens(p["text"])
        lines = len(p["text"].splitlines())
        collapsed_attr = " open" if p["id"] != "t1_v1_legacy" else ""
        nav_items.append(
            f'<a href="#{p["id"]}" class="nav-link" data-id="{p["id"]}">'
            f'<span class="nav-idx">{idx:02d}</span>'
            f'<span class="nav-title">{html.escape(p["title"])}</span>'
            f'<span class="nav-tok">~{toks}t</span>'
            f"</a>"
        )
        escaped_text = html.escape(p["text"])
        cards.append(
            f"""
            <section id="{p["id"]}" class="prompt-card" data-search="{html.escape((p["title"] + " " + p["const_name"] + " " + p["source"] + " " + p["text"]).lower())}">
              <details{collapsed_attr}>
                <summary class="card-header">
                  <div>
                    <div class="group-label">{html.escape(p["group"])}</div>
                    <h2>{html.escape(p["title"])}</h2>
                    <div class="meta-row">
                      <span class="badge badge-code">{html.escape(p["const_name"])}</span>
                      <span class="badge badge-model">{html.escape(p["model"])}</span>
                      <span class="badge badge-mode">{html.escape(p["mode"])}</span>
                      <span class="badge badge-score">{html.escape(p["eval_score"])}</span>
                      <span class="badge badge-stats">{lines} lines · ~{toks} tokens</span>
                    </div>
                    <div class="source-path">Source: <code>{html.escape(p["source"])}</code></div>
                  </div>
                  <div class="header-actions" onclick="event.stopPropagation()">
                    <button class="btn-copy" onclick="copyPrompt('{p["id"]}')">Copy Raw</button>
                  </div>
                </summary>
                <div class="card-body">
                  <pre class="prompt-pre" id="pre-{p["id"]}">{escaped_text}</pre>
                  <div class="notes-box">
                    <label for="note-{p["id"]}">Review notes for <code>{html.escape(p["const_name"])}</code> (auto-saved locally):</label>
                    <textarea id="note-{p["id"]}" data-note-id="{p["id"]}" data-note-title="{html.escape(p["const_name"] + ' (' + p["source"] + ')')}" placeholder="Jot edits, wording tweaks, edge cases to tighten..."></textarea>
                  </div>
                </div>
              </details>
            </section>
            """
        )

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Mistral Staffing — Production System Prompts Review</title>
  <style>
    :root {{
      --bg: #0f172a;
      --panel: #111827;
      --card: #1e293b;
      --border: #334155;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #f97316;
      --accent-soft: rgba(249, 115, 22, 0.14);
      --green: #10b981;
      --blue: #38bdf8;
      --code-bg: #0b1220;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      font-family: Inter, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      display: grid;
      grid-template-columns: 310px 1fr;
      min-height: 100vh;
    }}
    aside {{
      position: sticky;
      top: 0;
      height: 100vh;
      overflow-y: auto;
      background: var(--panel);
      border-right: 1px solid var(--border);
      padding: 20px 16px;
      display: flex;
      flex-direction: column;
      gap: 14px;
    }}
    .brand {{
      display: flex;
      align-items: center;
      gap: 10px;
      font-weight: 700;
      font-size: 15px;
      color: #fff;
    }}
    .brand-dot {{
      width: 10px;
      height: 10px;
      border-radius: 3px;
      background: var(--accent);
      box-shadow: 0 0 12px var(--accent);
    }}
    .summary-box {{
      background: rgba(255,255,255,0.03);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 10px 12px;
      font-size: 12px;
      color: var(--muted);
      line-height: 1.5;
    }}
    .summary-box strong {{ color: #fff; }}
    #search {{
      width: 100%;
      padding: 9px 11px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--code-bg);
      color: #fff;
      font-size: 13px;
      outline: none;
    }}
    #search:focus {{ border-color: var(--accent); }}
    nav {{
      display: flex;
      flex-direction: column;
      gap: 4px;
    }}
    .nav-link {{
      display: grid;
      grid-template-columns: 24px 1fr auto;
      align-items: center;
      gap: 6px;
      padding: 7px 8px;
      border-radius: 7px;
      text-decoration: none;
      color: var(--text);
      font-size: 12px;
      transition: background 0.15s;
    }}
    .nav-link:hover {{ background: rgba(255,255,255,0.06); }}
    .nav-idx {{ color: var(--accent); font-weight: 700; font-family: ui-monospace, monospace; font-size: 11px; }}
    .nav-title {{ overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .nav-tok {{ color: var(--muted); font-size: 11px; font-family: ui-monospace, monospace; }}
    .sidebar-actions {{
      margin-top: auto;
      display: flex;
      flex-direction: column;
      gap: 8px;
      padding-top: 10px;
      border-top: 1px solid var(--border);
    }}
    button {{
      cursor: pointer;
      border: 1px solid var(--border);
      background: #1e293b;
      color: #fff;
      border-radius: 8px;
      padding: 8px 12px;
      font-size: 12px;
      font-weight: 600;
      transition: all 0.15s;
    }}
    button:hover {{ border-color: var(--accent); background: #263449; }}
    .btn-primary {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
    .btn-primary:hover {{ background: #ea580c; }}
    main {{
      padding: 28px 36px 80px;
      max-width: 1120px;
      width: 100%;
    }}
    .page-head {{
      margin-bottom: 24px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 16px;
    }}
    .page-head h1 {{ margin: 0 0 6px; font-size: 24px; color: #fff; }}
    .page-head p {{ margin: 0; color: var(--muted); font-size: 13px; }}
    .prompt-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 14px;
      margin-bottom: 18px;
      overflow: hidden;
    }}
    .prompt-card.hidden {{ display: none; }}
    .card-header {{
      list-style: none;
      padding: 16px 20px;
      cursor: pointer;
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 16px;
      background: rgba(255,255,255,0.02);
    }}
    .card-header::-webkit-details-marker {{ display: none; }}
    .group-label {{
      font-size: 11px;
      text-transform: uppercase;
      letter-spacing: 0.08em;
      color: var(--accent);
      font-weight: 700;
      margin-bottom: 4px;
    }}
    .card-header h2 {{ margin: 0 0 8px; font-size: 17px; color: #fff; }}
    .meta-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }}
    .badge {{
      font-size: 11px;
      padding: 3px 8px;
      border-radius: 999px;
      font-weight: 600;
      border: 1px solid transparent;
    }}
    .badge-code {{ background: rgba(56, 189, 248, 0.12); color: var(--blue); border-color: rgba(56,189,248,0.28); font-family: ui-monospace, monospace; }}
    .badge-model {{ background: var(--accent-soft); color: #fdba74; border-color: rgba(249,115,22,0.3); }}
    .badge-mode {{ background: rgba(148,163,184,0.12); color: #cbd5e1; }}
    .badge-score {{ background: rgba(16,185,129,0.14); color: #6ee7b7; border-color: rgba(16,185,129,0.3); }}
    .badge-stats {{ background: rgba(255,255,255,0.05); color: var(--muted); font-family: ui-monospace, monospace; }}
    .source-path {{ font-size: 12px; color: var(--muted); }}
    .source-path code {{ color: #cbd5e1; font-family: ui-monospace, monospace; }}
    .card-body {{ border-top: 1px solid var(--border); padding: 16px 20px 20px; }}
    .prompt-pre {{
      margin: 0;
      padding: 18px 20px;
      background: var(--code-bg);
      border: 1px solid #1e293b;
      border-radius: 10px;
      white-space: pre-wrap;
      word-break: break-word;
      font-family: "JetBrains Mono", "Fira Code", Consolas, ui-monospace, monospace;
      font-size: 12.8px;
      line-height: 1.62;
      color: #e2e8f0;
      max-height: 680px;
      overflow-y: auto;
    }}
    .xml-tag {{ color: #f472b6; font-weight: 600; }}
    .md-head {{ color: #fb923c; font-weight: 700; }}
    .md-bold {{ color: #f8fafc; font-weight: 700; }}
    .md-code {{ color: #7dd3fc; background: rgba(56,189,248,0.09); padding: 1px 4px; border-radius: 4px; }}
    mark {{ background: #facc15; color: #0f172a; border-radius: 3px; padding: 0 2px; }}
    .notes-box {{
      margin-top: 14px;
      display: flex;
      flex-direction: column;
      gap: 6px;
    }}
    .notes-box label {{ font-size: 12px; color: var(--muted); }}
    .notes-box textarea {{
      width: 100%;
      min-height: 62px;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: rgba(15,23,42,0.75);
      color: #fff;
      font-family: inherit;
      font-size: 13px;
      resize: vertical;
    }}
    .notes-box textarea:focus {{ outline: none; border-color: var(--accent); }}
    .toast {{
      position: fixed;
      bottom: 20px;
      right: 24px;
      background: var(--green);
      color: #052e16;
      padding: 10px 16px;
      border-radius: 10px;
      font-weight: 700;
      font-size: 13px;
      opacity: 0;
      pointer-events: none;
      transition: opacity 0.2s;
    }}
    .toast.show {{ opacity: 1; }}
    @media (max-width: 960px) {{
      body {{ grid-template-columns: 1fr; }}
      aside {{ position: static; height: auto; }}
      main {{ padding: 20px; }}
    }}
  </style>
</head>
<body>
  <aside>
    <div class="brand"><span class="brand-dot"></span>Mistral Staffing · Prompt Review</div>
    <div class="summary-box">
      <strong>8 production prompts</strong> + <strong>6 tool schemas</strong><br/>
      Total active prompts: <strong>~{total_prod_tokens:,} tokens</strong><br/>
      Generated live: <strong>{now_str}</strong>
    </div>
    <input id="search" type="search" placeholder="Filter prompts or search text..." />
    <nav>{"".join(nav_items)}</nav>
    <div class="sidebar-actions">
      <button onclick="toggleAll(true)">Expand All</button>
      <button onclick="toggleAll(false)">Collapse All</button>
      <button class="btn-primary" onclick="exportNotes()">Copy My Review Notes</button>
    </div>
  </aside>
  <main>
    <div class="page-head">
      <h1>Production System Prompts &amp; Tool Schemas — Full Review</h1>
      <p>100% verbatim export from <code>backend/</code>. Add comments under any prompt (saved in browser localStorage) and click <strong>Copy My Review Notes</strong> to send edits back.</p>
    </div>
    {"".join(cards)}
  </main>
  <div id="toast" class="toast">Copied!</div>
  <script>
    function showToast(msg) {{
      const t = document.getElementById("toast");
      t.textContent = msg;
      t.classList.add("show");
      setTimeout(() => t.classList.remove("show"), 1800);
    }}

    // Light syntax highlighting for prompt readability (headers, XML spotlighting tags, bold, inline code)
    document.querySelectorAll(".prompt-pre").forEach((el) => {{
      if (el.id === "pre-tool_schemas") return;
      let s = el.innerHTML;
      s = s.replace(/^(##[^\\n]+)/gm, '<span class="md-head">$1</span>');
      s = s.replace(/(&lt;\\/?[a-z_]+&gt;)/g, '<span class="xml-tag">$1</span>');
      s = s.replace(/`([^`\\n]+)`/g, '<span class="md-code">`$1`</span>');
      s = s.replace(/\\*\\*([^*\\n]+)\\*\\*/g, '<span class="md-bold">**$1**</span>');
      el.innerHTML = s;
    }});

    function copyPrompt(id) {{
      const el = document.getElementById("pre-" + id);
      navigator.clipboard.writeText(el.innerText).then(() => showToast("Prompt copied!"));
    }}

    function toggleAll(open) {{
      document.querySelectorAll(".prompt-card details").forEach((d) => (d.open = open));
    }}

    // Persist review notes in localStorage
    document.querySelectorAll("textarea[data-note-id]").forEach((ta) => {{
      const key = "mistral_prompt_note_" + ta.dataset.noteId;
      ta.value = localStorage.getItem(key) || "";
      ta.addEventListener("input", () => localStorage.setItem(key, ta.value));
    }});

    function exportNotes() {{
      const parts = [];
      document.querySelectorAll("textarea[data-note-id]").forEach((ta) => {{
        const val = ta.value.trim();
        if (val) parts.push("### " + ta.dataset.noteTitle + "\\n" + val);
      }});
      if (!parts.length) {{
        showToast("No review notes yet!");
        return;
      }}
      navigator.clipboard.writeText(parts.join("\\n\\n")).then(() => showToast("All review notes copied!"));
    }}

    // Live search filter
    const searchInput = document.getElementById("search");
    searchInput.addEventListener("input", () => {{
      const q = searchInput.value.trim().toLowerCase();
      document.querySelectorAll(".prompt-card").forEach((card) => {{
        const match = !q || card.dataset.search.includes(q);
        card.classList.toggle("hidden", !match);
      }});
    }});
  </script>
</body>
</html>
"""


def main() -> None:
    out_path = Path(__file__).resolve().parent.parent / "docs" / "prompts-review.html"
    out_path.write_text(build_html(), encoding="utf-8")
    print(f"Generated {out_path} ({len(PROMPTS)} sections)")


if __name__ == "__main__":
    main()
