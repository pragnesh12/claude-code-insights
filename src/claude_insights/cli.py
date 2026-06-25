#!/usr/bin/env python3
"""
claude-code-insights — session history browser + token/cost analytics + productivity insights.

An unofficial, local-only tool for exploring your Claude Code session history.
Not affiliated with or endorsed by Anthropic.

Usage:
    claude-insights              # CLI summary + write claude_insights.html
    claude-insights --open       # also open in browser
    claude-insights --cli-only   # terminal output only, skip HTML
    claude-insights --dir PATH   # custom projects directory
    claude-insights --out FILE   # custom HTML output filename

    (or run the module directly: python3 -m claude_insights ...)
"""

import argparse
import json
import math
import re
import sys
import webbrowser
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

try:
    from claude_insights import __version__
except ImportError:  # running the file directly, outside the installed package
    __version__ = "0.1.0"

# ── Tunables ──────────────────────────────────────────────────────────────────
MAX_BLOCK_CHARS       = 4000
SIMILARITY_THRESHOLD  = 0.80
PROMPT_CLUSTER_MIN    = 3
PROMPT_SAMPLE_CAP     = 2000
COST_PER_1M_INPUT     = 5.00   # USD — Claude Opus pricing (most common for Claude Code)
COST_PER_1M_OUTPUT    = 25.00

# ── Token estimation (tiktoken optional) ─────────────────────────────────────
try:
    import tiktoken as _tiktoken
    _enc = _tiktoken.get_encoding("cl100k_base")
    def estimate_tokens(text: str) -> int:
        return len(_enc.encode(text))
    TOKEN_METHOD = "tiktoken cl100k_base"
except ImportError:
    def estimate_tokens(text: str) -> int:
        return len(text) // 4
    TOKEN_METHOD = "char estimate (÷4)"


def parse_timestamp(ts):
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return None


def extract_text(content):
    """Return (text, tool_names). content may be str or list of typed blocks."""
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return str(content), []

    parts, tools = [], []
    for block in content:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        btype = block.get("type")
        if btype == "text":
            parts.append(block.get("text", ""))
        elif btype == "thinking":
            parts.append("[thinking] " + block.get("thinking", ""))
        elif btype == "tool_use":
            name = block.get("name", "tool")
            tools.append(name)
            inp = json.dumps(block.get("input", {}), ensure_ascii=False)
            if len(inp) > MAX_BLOCK_CHARS:
                inp = inp[:MAX_BLOCK_CHARS] + " …(truncated)"
            parts.append(f"[tool_use: {name}] {inp}")
        elif btype == "tool_result":
            res = block.get("content", "")
            if isinstance(res, list):
                res = " ".join(b.get("text", "") for b in res if isinstance(b, dict))
            res = str(res)
            if len(res) > MAX_BLOCK_CHARS:
                res = res[:MAX_BLOCK_CHARS] + " …(truncated)"
            parts.append(f"[tool_result] {res}")
        else:
            parts.append(json.dumps(block, ensure_ascii=False)[:500])
    return "\n".join(p for p in parts if p), tools


def decode_project_name(folder_name: str) -> str:
    return folder_name.replace("-", "/", 1) if folder_name.startswith("-") else folder_name


def parse_session_file(path: Path):
    messages, summary, cwd, first_prompt = [], None, None, None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue

                etype = entry.get("type")
                cwd = cwd or entry.get("cwd")

                if etype == "summary":
                    summary = entry.get("summary") or summary
                    continue

                msg = entry.get("message")
                if not isinstance(msg, dict):
                    continue

                role = msg.get("role", etype or "unknown")
                text, tools = extract_text(msg.get("content", ""))
                ts = entry.get("timestamp")

                if role == "user" and text and not text.startswith("[tool_result]"):
                    if first_prompt is None:
                        first_prompt = text

                messages.append({"role": role, "text": text, "ts": ts, "tools": tools})
    except OSError:
        return None

    if not messages:
        return None

    times = [t for t in (parse_timestamp(m["ts"]) for m in messages) if t]
    start = min(times) if times else None
    end   = max(times) if times else None
    user_msgs = [m for m in messages if m["role"] == "user"
                 and not m["text"].startswith("[tool_result]")]
    title = summary or (first_prompt[:80] if first_prompt else path.stem[:8])

    return {
        "id": path.stem,
        "file": str(path),
        "cwd": cwd or "",
        "project": "",   # set by collect_sessions
        "title": title,
        "start": start.isoformat() if start else "",
        "end":   end.isoformat()   if end   else "",
        "mtime": path.stat().st_mtime,
        "num_messages": len(messages),
        "num_prompts":  len(user_msgs),
        "messages":     messages,
    }


def collect_sessions(projects_dir: Path):
    sessions = []
    for jsonl in sorted(projects_dir.glob("*/*.jsonl")):
        s = parse_session_file(jsonl)
        if s:
            s["project"] = s["cwd"] or decode_project_name(jsonl.parent.name)
            sessions.append(s)
    sessions.sort(key=lambda s: s["mtime"], reverse=True)
    return sessions


def enrich_session(s: dict) -> None:
    """Add analytics fields to session dict in-place."""
    tool_calls = Counter()
    input_tokens = 0
    output_tokens = 0

    for m in s["messages"]:
        tokens = estimate_tokens(m["text"] or "")
        if m["role"] == "user":
            input_tokens += tokens
        else:
            output_tokens += tokens
        for t in m.get("tools", []):
            tool_calls[t] += 1

    cost = (input_tokens / 1_000_000 * COST_PER_1M_INPUT +
            output_tokens / 1_000_000 * COST_PER_1M_OUTPUT)

    duration = None
    if s["start"] and s["end"]:
        t0 = parse_timestamp(s["start"])
        t1 = parse_timestamp(s["end"])
        if t0 and t1:
            duration = int((t1 - t0).total_seconds())

    s["input_tokens"]    = input_tokens
    s["output_tokens"]   = output_tokens
    s["est_cost_usd"]    = round(cost, 4)
    s["tool_calls"]      = dict(tool_calls)
    s["duration_seconds"] = duration
    s["token_method"]    = TOKEN_METHOD


_STOPWORDS = {
    "a","an","the","and","or","but","in","on","at","to","for","of","with",
    "is","it","this","that","i","you","we","my","your","can","do","be",
    "have","has","was","are","not","if","as","by","from","so","no","yes",
}


def _words(text: str):
    tokens = re.findall(r"[a-z]+", text.lower())
    return set(t for t in tokens if t not in _STOPWORDS and len(t) > 1)


def _jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def compute_prompt_clusters(all_prompts: list) -> list:
    """Return list of {count, example} for clusters with >= PROMPT_CLUSTER_MIN members."""
    import random
    sample = all_prompts
    if len(sample) > PROMPT_SAMPLE_CAP:
        sample = random.sample(all_prompts, PROMPT_SAMPLE_CAP)

    word_sets = [_words(p) for p in sample]
    n = len(sample)
    assigned = [-1] * n   # cluster id per prompt
    clusters = []         # list of member indices

    for i in range(n):
        if assigned[i] >= 0:
            continue
        group = [i]
        for j in range(i + 1, n):
            if assigned[j] >= 0:
                continue
            if _jaccard(word_sets[i], word_sets[j]) >= SIMILARITY_THRESHOLD:
                group.append(j)
        if len(group) >= PROMPT_CLUSTER_MIN:
            cid = len(clusters)
            clusters.append(group)
            for idx in group:
                assigned[idx] = cid

    result = []
    for group in clusters:
        result.append({"count": len(group), "example": sample[group[0]][:200]})
    result.sort(key=lambda c: c["count"], reverse=True)
    return result


def _compute_streaks(ppd: dict) -> dict:
    from datetime import date, timedelta
    today = date.today()
    dates = [(today - timedelta(days=i)).isoformat() for i in range(365)]
    longest = cur = 0
    longest_end = cur_end = None
    for d in reversed(dates):
        if ppd.get(d, 0) > 0:
            cur += 1
            cur_end = d
            if cur > longest:
                longest = cur
                longest_end = cur_end
        else:
            cur = 0
            cur_end = None
    current = 0
    for i in range(365):
        d = (today - timedelta(days=i)).isoformat()
        if ppd.get(d, 0) > 0:
            current += 1
        else:
            break
    return {"longest": longest, "longest_end": longest_end, "current": current}


def _trend_arrow(ppd: dict) -> str:
    from datetime import date, timedelta
    today = date.today()
    last7 = sum(ppd.get((today - timedelta(days=i)).isoformat(), 0) for i in range(7))
    prev7 = sum(ppd.get((today - timedelta(days=i)).isoformat(), 0) for i in range(7, 14))
    if prev7 == 0:
        return ""
    pct = round((last7 - prev7) / prev7 * 100)
    if pct > 0:
        return f' <span style="color:#4caf7d;font-size:13px">&#8593;{pct}%</span>'
    elif pct < 0:
        return f' <span style="color:#e05c5c;font-size:13px">&#8595;{abs(pct)}%</span>'
    return ' <span style="color:var(--muted);font-size:13px">&#8594;</span>'


def _cost_color(cost: float) -> str:
    if cost < 0.10:
        return "#4caf7d"
    if cost < 0.50:
        return "#f0b429"
    return "#e05c5c"


def _fmt_tokens(n: int) -> str:
    if n >= 1_000_000:
        return f"{n/1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n/1_000:.0f}K"
    return str(n)


def print_cli_summary(analytics: dict, out_path: str = "") -> None:
    a = analytics
    line = "━" * 45
    top_tool = a["tool_counts"].most_common(1)
    top_tool_str = f"{top_tool[0][0]} ({top_tool[0][1]:,} calls)" if top_tool else "n/a"

    print(f"\nClaude Insights — {a['total_sessions']} sessions · "
          f"{len(a['cost_by_project'])} projects")
    print(line)
    print(f"Est. tokens:     {_fmt_tokens(a['total_input_tokens'])} input · "
          f"{_fmt_tokens(a['total_output_tokens'])} output")
    print(f"Est. cost:       ~${a['total_cost_usd']:.2f}  (Opus pricing)")
    print(f"Top tool:        {top_tool_str}")
    if a["busiest_day"]:
        print(f"Busiest day:     {a['busiest_day']}")
    if a["longest_session_label"]:
        print(f"Longest session: {a['longest_session_label']}")
    print(f"Token method:    {a['token_method']}")
    if out_path:
        print(f"Wrote:           {out_path}")
    print()


def compute_analytics(sessions: list) -> dict:
    total_input = total_output = 0
    tool_counts = Counter()
    cost_by_project = defaultdict(float)
    prompts_per_day = defaultdict(int)
    activity_grid = defaultdict(int)
    all_prompts = []
    durations = []
    prompt_lengths = {"<50": 0, "50-200": 0, "200-500": 0, "500+": 0}

    for s in sessions:
        enrich_session(s)
        total_input  += s["input_tokens"]
        total_output += s["output_tokens"]
        proj = s.get("project") or s.get("cwd") or "(unknown)"
        cost_by_project[proj] += s["est_cost_usd"]
        for tool, cnt in s["tool_calls"].items():
            tool_counts[tool] += cnt
        if s["duration_seconds"] is not None:
            durations.append(s["duration_seconds"])

        for m in s["messages"]:
            if m["role"] == "user" and not m["text"].startswith("[tool_result]"):
                all_prompts.append(m["text"])
                ln = len(m["text"])
                if ln < 50:       prompt_lengths["<50"]     += 1
                elif ln < 200:    prompt_lengths["50-200"]  += 1
                elif ln < 500:    prompt_lengths["200-500"] += 1
                else:             prompt_lengths["500+"]    += 1
                dt = parse_timestamp(m["ts"])
                if dt:
                    day = dt.strftime("%Y-%m-%d")
                    prompts_per_day[day] += 1
                    activity_grid[(day, dt.hour)] += 1

    total_cost = sum(s["est_cost_usd"] for s in sessions)

    # Duration stats
    dur_stats = {}
    if durations:
        dur_stats = {
            "avg":     int(sum(durations) / len(durations)),
            "median":  sorted(durations)[len(durations) // 2],
            "longest": max(durations),
            "shortest": min(durations),
        }

    # Busiest day
    busiest_day_str = ""
    if prompts_per_day:
        bd, bc = max(prompts_per_day.items(), key=lambda x: x[1])
        busiest_day_str = f"{bd} ({bc} prompts)"

    prompts_by_project: dict = {}
    for s in sessions:
        proj = s.get("project") or s.get("cwd") or "(unknown)"
        prompts_by_project[proj] = prompts_by_project.get(proj, 0) + s["num_prompts"]

    # Busiest project
    busiest_proj = max(prompts_by_project, key=prompts_by_project.get) if prompts_by_project else ""

    # Longest session label
    longest_label = ""
    sessions_with_dur = [s for s in sessions if s["duration_seconds"] is not None]
    if sessions_with_dur:
        ls = max(sessions_with_dur, key=lambda s: s["duration_seconds"])
        d = ls["duration_seconds"]
        h, m = divmod(d, 3600)
        m //= 60
        longest_label = f"{ls['title']} ({h}h {m:02d}m)" if h else f"{ls['title']} ({m}m)"

    top_expensive = sorted(sessions, key=lambda s: s["est_cost_usd"], reverse=True)[:10]

    return {
        "total_sessions": len(sessions),
        "total_prompts":  sum(s["num_prompts"] for s in sessions),
        "total_input_tokens":  total_input,
        "total_output_tokens": total_output,
        "total_cost_usd": round(total_cost, 2),
        "token_method": TOKEN_METHOD,
        "tool_counts": tool_counts,
        "cost_by_project": dict(cost_by_project),
        "top_expensive": top_expensive,
        "prompts_per_day": dict(prompts_per_day),
        "activity_grid": {f"{k[0]}:{k[1]}": v for k, v in activity_grid.items()},
        "duration_stats": dur_stats,
        "prompt_clusters": compute_prompt_clusters(all_prompts),
        "prompt_length_buckets": prompt_lengths,
        "prompts_by_project": prompts_by_project,
        "busiest_day": busiest_day_str,
        "busiest_project_by_prompts": busiest_proj,
        "longest_session_label": longest_label,
        "streaks": _compute_streaks(dict(prompts_per_day)),
    }


# ── HTML constants ────────────────────────────────────────────────────────────

_HTML_HEAD = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Claude Insights</title>
<style>
  :root {
    --bg:#14110D; --panel:#1C1813; --panel2:#251F18; --border:#33291E;
    --text:#ECE5D8; --muted:#9C9182; --accent:#d97757; --user:#6E97D6; --assistant:#d97757;
    --green:#5FB389; --blue:#6E97D6;
    --topbar:50px;
    --mono:ui-monospace,"SF Mono","JetBrains Mono","Cascadia Code",Menlo,Consolas,monospace;
    --accent-soft:rgba(217,119,87,.14);
  }
  * { box-sizing:border-box; }
  body { margin:0; font:14px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Inter,sans-serif;
         background:var(--bg); color:var(--text); height:100vh; overflow:hidden;
         -webkit-font-smoothing:antialiased; text-rendering:optimizeLegibility; }

  /* Top bar — wordmark + tabs */
  .tabbar { display:flex; align-items:center; gap:0; height:var(--topbar);
            border-bottom:1px solid var(--border); background:var(--panel);
            padding:0 20px; box-shadow:0 1px 0 rgba(0,0,0,.3); }
  .brand { display:flex; align-items:baseline; gap:7px; font-size:15px; font-weight:600;
           letter-spacing:.2px; color:var(--text); }
  .brand em { font-style:normal; color:var(--muted); font-weight:500; }
  .brand .mark { color:var(--accent); font-size:12px; transform:translateY(-1px); }
  .tabs { display:flex; margin-left:auto; height:100%; }
  .tabbar button { background:none; border:none; border-bottom:2px solid transparent;
    color:var(--muted); cursor:pointer; font:13px/1 inherit; letter-spacing:.3px; padding:0 16px;
    height:100%; display:inline-flex; align-items:center;
    transition:color .15s,border-color .15s; }
  .tabbar button.active { color:var(--text); border-bottom-color:var(--accent); }
  .tabbar button:hover:not(.active) { color:var(--text); }
  .localtag { margin-left:18px; font:11px/1 var(--mono); color:var(--muted);
              border:1px solid var(--border); border-radius:999px; padding:5px 10px; letter-spacing:.3px; }
  .localtag::before { content:"\25CF"; color:var(--green); margin-right:5px; font-size:8px; vertical-align:middle; }
  .tabpanel { display:none; height:calc(100vh - var(--topbar)); overflow:hidden; }
  .tabpanel.active { display:flex; }

  /* History tab — sidebar + main */
  .app { display:grid; grid-template-columns:360px 1fr; height:100%; width:100%; }

  /* Sidebar */
  .sidebar { border-right:1px solid var(--border); background:var(--panel);
             display:flex; flex-direction:column; min-height:0; }
  .sidebar header { padding:14px 16px; border-bottom:1px solid var(--border); }
  .sidebar h1 { margin:0 0 4px; font-size:14px; font-weight:600; letter-spacing:.2px; }
  .sidebar .meta { color:var(--muted); font:11px/1.4 var(--mono); }
  .controls { padding:10px 12px; border-bottom:1px solid var(--border);
              display:flex; flex-direction:column; gap:8px; }
  .row { display:flex; gap:8px; }
  input[type=search], select { width:100%; padding:7px 9px; border-radius:8px;
        border:1px solid var(--border); background:var(--panel2); color:var(--text); font-size:13px; }
  .toggle { display:flex; align-items:center; gap:6px; color:var(--muted); font-size:12px; cursor:pointer; }
  .btn { padding:6px 10px; border-radius:7px; border:1px solid var(--border); background:var(--panel2);
         color:var(--text); font-size:12px; cursor:pointer; white-space:nowrap;
         transition:border-color .15s,color .15s,background .15s; }
  .btn:hover { border-color:var(--accent); color:var(--accent); background:var(--accent-soft); }
  .exportbar { display:flex; gap:6px; flex-wrap:wrap; }
  .exportbar .lbl { color:var(--muted); font-size:11px; width:100%; margin-bottom:-2px; }

  .list { overflow-y:auto; flex:1 1 auto; min-height:0; }
  .item { padding:11px 14px; border-bottom:1px solid var(--border); cursor:pointer;
          border-left:3px solid transparent; position:relative; }
  .item:hover { background:var(--panel2); }
  .item.active { background:var(--panel2); border-left-color:var(--accent); }
  .item .t { font-weight:600; font-size:13px; margin-bottom:3px; padding-right:24px;
             overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .item .proj { color:var(--muted); font-size:11px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .item .s { color:var(--muted); font:11px/1.3 var(--mono); display:flex; gap:10px; margin-top:3px; }
  .item .qexp { position:absolute; top:8px; right:8px; opacity:0; padding:2px 7px; font-size:13px; line-height:1; }
  .item:hover .qexp { opacity:1; }

  .main { overflow-y:auto; padding:24px 32px; min-width:0; }
  .empty { color:var(--muted); margin-top:80px; text-align:center; }
  .convhead { margin-bottom:20px; padding-bottom:14px; border-bottom:1px solid var(--border); }
  .convhead h2 { margin:0 0 6px; font-size:18px; }
  .convhead .path { color:var(--muted); font-size:12px; font-family:ui-monospace,monospace; word-break:break-all; }
  .stats { display:flex; gap:18px; margin:10px 0; color:var(--muted); font-size:12px; }
  .stats b { color:var(--text); font-family:var(--mono); }
  .exprow { display:flex; gap:6px; flex-wrap:wrap; align-items:center; margin-top:4px; }
  .exprow .lbl { color:var(--muted); font-size:11px; margin-right:2px; }

  .msg { margin:14px 0; position:relative; }
  .msg .role { font-size:11px; text-transform:uppercase; letter-spacing:.5px; font-weight:700; margin-bottom:4px; }
  .msg.user .role { color:var(--user); }
  .msg.assistant .role { color:var(--assistant); }
  .msg .body { white-space:pre-wrap; word-break:break-word; background:var(--panel);
               border:1px solid var(--border); border-radius:10px; padding:12px 14px; font-size:13.5px;
               max-height:520px; overflow:auto; }
  .msg.user .body { border-left:3px solid var(--user); }
  .msg .ts { color:var(--muted); font-size:11px; margin-top:4px; }
  .msg .copy { position:absolute; top:0; right:0; opacity:0; transition:opacity .12s; padding:2px 8px; font-size:11px; }
  .msg:hover .copy { opacity:1; }
  mark { background:var(--accent); color:#000; border-radius:3px; padding:0 2px; }
  .toolbadge { display:inline-block; background:var(--panel2); border:1px solid var(--border);
               color:var(--muted); border-radius:6px; padding:0 6px; font-size:11px; margin:2px 2px 0 0; }
  .toast { position:fixed; bottom:20px; left:50%; transform:translateX(-50%); background:var(--accent);
           color:#000; padding:8px 16px; border-radius:8px; font-size:13px; font-weight:600;
           opacity:0; transition:opacity .2s; pointer-events:none; }
  .toast.show { opacity:1; }
  .privacy { padding:9px 16px; border-top:1px solid var(--border); color:var(--muted); font:10.5px/1.5 var(--mono); }

  /* polish */
  ::selection { background:var(--accent-soft); }
  *::-webkit-scrollbar { width:10px; height:10px; }
  *::-webkit-scrollbar-thumb { background:var(--border); border-radius:6px; border:2px solid var(--panel); }
  *::-webkit-scrollbar-thumb:hover { background:#4A3B2B; }
  * { scrollbar-width:thin; scrollbar-color:var(--border) transparent; }
  input[type=search]:focus, select:focus { outline:none; border-color:var(--accent);
    box-shadow:0 0 0 3px var(--accent-soft); }
  input[type=search]::placeholder { color:var(--muted); }
  .btn:focus-visible, .tabbar button:focus-visible { outline:2px solid var(--accent); outline-offset:2px; }
  @media (prefers-reduced-motion: reduce) { * { transition:none !important; animation:none !important; } }
</style>
</head>
<body>
<header class="tabbar">
  <div class="brand"><span class="mark">&#9670;</span> claude <em>insights</em></div>
  <nav class="tabs">
    <button class="active" onclick="switchTab('history',this)">History</button>
    <button onclick="switchTab('analytics',this)">Analytics</button>
    <button onclick="switchTab('productivity',this)">Productivity</button>
  </nav>
  <span class="localtag">local-only</span>
</header>
"""

_HTML_TAB_SHELL_OPEN  = '<div id="tab-{id}" class="tabpanel{active}">'
_HTML_TAB_SHELL_CLOSE = '</div>'

_HTML_FOOT = r"""
<div class="toast" id="toast"></div>
<script>
function switchTab(id, btn) {
  document.querySelectorAll('.tabpanel').forEach(p => p.classList.remove('active'));
  document.querySelectorAll('.tabbar button').forEach(b => b.classList.remove('active'));
  document.getElementById('tab-' + id).classList.add('active');
  btn.classList.add('active');
}
function dismissInsight(key, el) {
  localStorage.setItem('ci_dim_' + key, '1');
  el.closest('.insight-card').style.display = 'none';
}
window.addEventListener('DOMContentLoaded', function() {
  document.querySelectorAll('.insight-card[data-key]').forEach(function(c) {
    if (localStorage.getItem('ci_dim_' + c.dataset.key)) c.style.display = 'none';
  });
});
</script>
</body>
</html>"""

_HISTORY_HTML = r"""<div class="app">
  <div class="sidebar">
    <header>
      <h1>Claude Code History</h1>
      <div class="meta">__SESSION_COUNT__ sessions · __PROMPT_COUNT__ prompts · __GENERATED__</div>
    </header>
    <div class="controls">
      <input type="search" id="search" placeholder="Search prompts &amp; responses…">
      <div class="row">
        <select id="project"></select>
        <select id="sort">
          <option value="recent">Newest</option>
          <option value="oldest">Oldest</option>
          <option value="prompts">Most prompts</option>
        </select>
      </div>
      <label class="toggle"><input type="checkbox" id="promptsOnly"> Show prompts only</label>
      <div class="exportbar">
        <span class="lbl">Export ALL prompts:</span>
        <button class="btn" id="expMd">Markdown</button>
        <button class="btn" id="expCsv">CSV</button>
        <button class="btn" id="expJson">Everything (JSON)</button>
      </div>
    </div>
    <div class="list" id="list"></div>
    <div class="privacy">Transcripts may contain code paths &amp; secrets. Review before sharing.<br>
      Unofficial tool — not affiliated with Anthropic. Costs are estimates, not real API charges.</div>
  </div>
  <div class="main" id="main">
    <div class="empty">Select a session on the left to view it.</div>
  </div>
</div>"""

_HISTORY_JS = r"""<script>
let active = null;
let filtered = [];
const $ = id => document.getElementById(id);
const listEl=$('list'), mainEl=$('main'), searchEl=$('search'),
      projectEl=$('project'), sortEl=$('sort'), promptsOnlyEl=$('promptsOnly'), toastEl=$('toast');

function esc(s){ const d=document.createElement('div'); d.textContent=s==null?'':s; return d.innerHTML; }
function fmt(iso){ if(!iso) return ''; const d=new Date(iso); return isNaN(d)?'':d.toLocaleString(); }
function isPrompt(m){ return m.role==='user' && !(m.text||'').startsWith('[tool_result]'); }
function highlight(text,q){
  const e=esc(text); if(!q) return e;
  try { return e.replace(new RegExp('('+q.replace(/[.*+?^${}()|[\]\\]/g,'\\$&')+')','gi'),'<mark>$1</mark>'); }
  catch { return e; }
}
function toast(msg){ toastEl.textContent=msg; toastEl.classList.add('show');
  clearTimeout(toast._t); toast._t=setTimeout(()=>toastEl.classList.remove('show'),1400); }
function download(name,text,mime){
  const blob=new Blob([text],{type:mime||'text/plain;charset=utf-8'});
  const url=URL.createObjectURL(blob), a=document.createElement('a');
  a.href=url; a.download=name; document.body.appendChild(a); a.click();
  document.body.removeChild(a); URL.revokeObjectURL(url);
}
function safeName(s){ return (s||'x').replace(/[^a-z0-9]+/gi,'_').replace(/^_+|_+$/g,'').slice(0,50)||'x'; }
function fileStem(s){
  const date=(s.start||'').slice(0,10)||'session';
  const proj=(s.project||'').split('/').filter(Boolean).pop()||'project';
  return `${date}_${safeName(proj)}_${(s.id||'').slice(0,8)}`;
}
function csvCell(s){ s=(s==null?'':String(s)); return '"'+s.replace(/"/g,'""')+'"'; }

/* ---- Single-session exporters ---- */
function sessionToMarkdown(s){
  let o=`# ${s.title}\n\n`;
  o+=`- **Project:** ${s.project||s.cwd}\n- **File:** \`${s.file}\`\n`;
  o+=`- **${s.num_prompts}** prompts · **${s.num_messages}** messages\n- ${s.start} → ${s.end}\n\n---\n\n`;
  for(const m of s.messages){ o+=`### ${m.role}${m.ts?' · '+m.ts:''}\n\n${m.text}\n\n`; }
  return o;
}
function sessionToText(s){
  let o=`${s.title}\n${s.project||s.cwd}\n${s.file}\n${'='.repeat(50)}\n\n`;
  for(const m of s.messages){ o+=`[${m.role}${m.ts?' '+m.ts:''}]\n${m.text}\n\n`; }
  return o;
}
function sessionPromptsCSV(s){
  const rows=[['index','timestamp','prompt']];
  s.messages.filter(isPrompt).forEach((m,i)=>rows.push([i+1, m.ts||'', m.text]));
  return rows.map(r=>r.map(csvCell).join(',')).join('\n');
}
function sessionToStandaloneHTML(s){
  const msgs=s.messages.map(m=>`<div class="m ${esc(m.role)}">
    <div class="r">${esc(m.role)}${m.ts?' · '+esc(m.ts):''}</div>
    <pre>${esc(m.text||'')}</pre></div>`).join('');
  return ['<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">',
    '<meta name="viewport" content="width=device-width, initial-scale=1">',
    '<title>',esc(s.title),'</title><style>',
    'body{font:14px/1.6 -apple-system,Segoe UI,Roboto,sans-serif;background:#0f1115;color:#e6e9ef;',
    'max-width:880px;margin:0 auto;padding:28px 20px}',
    'h1{font-size:20px;margin:0 0 6px}.meta{color:#8b93a3;font-size:12px;margin-bottom:20px;',
    'font-family:ui-monospace,monospace;word-break:break-all}',
    '.m{margin:16px 0}.r{font-size:11px;text-transform:uppercase;letter-spacing:.5px;font-weight:700;margin-bottom:4px}',
    '.m.user .r{color:#5b8def}.m.assistant .r{color:#d97757}',
    'pre{white-space:pre-wrap;word-break:break-word;background:#171a21;border:1px solid #2a2f3a;',
    'border-radius:10px;padding:12px 14px;margin:0;font:13px/1.55 ui-monospace,monospace}',
    '.m.user pre{border-left:3px solid #5b8def}</style></head><body>',
    '<h1>',esc(s.title),'</h1>',
    '<div class="meta">',esc(s.project||s.cwd),' · ',esc(s.id),'<br>',
    esc(s.num_prompts+' prompts · '+s.num_messages+' messages · '+s.start+' → '+s.end),'</div>',
    msgs,'</body></html>'].join('');
}
function copyText(t,label){ navigator.clipboard.writeText(t).then(()=>toast(label||'Copied')); }

/* ---- Bulk exporters ---- */
function allPromptsMarkdown(){
  let o=`# Claude Code Prompts\n\n_Exported ${new Date().toLocaleString()} · ${SESSIONS.length} sessions_\n\n`;
  for(const s of SESSIONS){
    const ps=s.messages.filter(isPrompt); if(!ps.length) continue;
    o+=`## ${s.title}\n_${s.project||s.cwd}_\n\n`;
    ps.forEach((p,i)=>{ o+=`${i+1}. ${p.text.replace(/\n/g,'\n   ')}\n`; });
    o+=`\n`;
  }
  return o;
}
function allPromptsCSV(){
  const rows=[['session','project','timestamp','prompt']];
  for(const s of SESSIONS) for(const m of s.messages) if(isPrompt(m))
    rows.push([s.title, s.project||s.cwd, m.ts||'', m.text]);
  return rows.map(r=>r.map(csvCell).join(',')).join('\n');
}

/* ---- Rendering ---- */
function projectList(){
  const set=new Set(SESSIONS.map(s=>s.project||s.cwd||'(unknown)'));
  return ['All projects', ...[...set].sort()];
}
function applyFilters(){
  const q=searchEl.value.trim().toLowerCase(), proj=projectEl.value;
  filtered=SESSIONS.filter(s=>{
    if(proj!=='All projects' && (s.project||s.cwd||'(unknown)')!==proj) return false;
    if(!q) return true;
    if((s.title||'').toLowerCase().includes(q)) return true;
    return s.messages.some(m=>(m.text||'').toLowerCase().includes(q));
  });
  const sort=sortEl.value;
  if(sort==='oldest') filtered.sort((a,b)=>a.mtime-b.mtime);
  else if(sort==='prompts') filtered.sort((a,b)=>b.num_prompts-a.num_prompts);
  else filtered.sort((a,b)=>b.mtime-a.mtime);
}
function renderList(){
  applyFilters();
  listEl.innerHTML = filtered.length ? filtered.map(s=>{
    const i=SESSIONS.indexOf(s);
    return `<div class="item ${active===i?'active':''}" data-i="${i}">
      <button class="qexp btn" data-exp="${i}" title="Quick export Markdown">⤓</button>
      <div class="t">${esc(s.title)}</div>
      <div class="proj">${esc(s.project||s.cwd||'')}</div>
      <div class="s"><span>${fmt(s.end||s.start)}</span><span>${s.num_prompts} prompts</span><span>${s.num_messages} msgs</span></div>
    </div>`;
  }).join('') : '<div class="empty" style="margin-top:30px">No matches.</div>';

  listEl.querySelectorAll('.item').forEach(el=>
    el.onclick=()=>{ active=+el.dataset.i; renderList(); renderConv(); el.scrollIntoView({block:'nearest'}); });
  listEl.querySelectorAll('.qexp').forEach(b=>b.onclick=e=>{
    e.stopPropagation(); const s=SESSIONS[+b.dataset.exp];
    download(fileStem(s)+'.md', sessionToMarkdown(s), 'text/markdown'); toast('Exported '+fileStem(s)+'.md'); });
}
function renderConv(){
  if(active===null) return;
  const s=SESSIONS[active], q=searchEl.value.trim();
  let msgs=s.messages; if(promptsOnlyEl.checked) msgs=msgs.filter(isPrompt);
  const body=msgs.map((m,idx)=>`
    <div class="msg ${esc(m.role)}">
      <button class="btn copy" data-i="${idx}">Copy</button>
      <div class="role">${esc(m.role)}</div>
      <div class="body">${highlight(m.text||'',q)}</div>
      ${(m.tools&&m.tools.length)?'<div>'+m.tools.map(t=>`<span class="toolbadge">${esc(t)}</span>`).join('')+'</div>':''}
      <div class="ts">${fmt(m.ts)}</div>
    </div>`).join('');
  mainEl.innerHTML=`
    <div class="convhead">
      <h2>${esc(s.title)}</h2>
      <div class="path">${esc(s.file)}</div>
      <div class="stats">
        <span><b>${s.num_prompts}</b> prompts</span><span><b>${s.num_messages}</b> messages</span>
        <span>${fmt(s.start)} → ${fmt(s.end)}</span>
      </div>
      <div class="exprow"><span class="lbl">Export this session:</span>
        <button class="btn" id="cMd">Markdown</button>
        <button class="btn" id="cHtml">HTML</button>
        <button class="btn" id="cJson">JSON</button>
        <button class="btn" id="cTxt">Text</button>
        <button class="btn" id="cCsv">Prompts CSV</button>
      </div>
      <div class="exprow"><span class="lbl">Copy:</span>
        <button class="btn" id="cCopyAll">Full conversation</button>
        <button class="btn" id="cCopyPrompts">Prompts only</button>
      </div>
    </div>${body}`;
  mainEl.scrollTop=0;
  const stem=fileStem(s);
  $('cMd').onclick   =()=>download(stem+'.md',  sessionToMarkdown(s),'text/markdown');
  $('cHtml').onclick =()=>download(stem+'.html',sessionToStandaloneHTML(s),'text/html');
  $('cJson').onclick =()=>download(stem+'.json',JSON.stringify(s,null,2),'application/json');
  $('cTxt').onclick  =()=>download(stem+'.txt', sessionToText(s),'text/plain');
  $('cCsv').onclick  =()=>download(stem+'_prompts.csv',sessionPromptsCSV(s),'text/csv');
  $('cCopyAll').onclick    =()=>copyText(sessionToText(s),'Conversation copied');
  $('cCopyPrompts').onclick=()=>copyText(s.messages.filter(isPrompt).map(m=>m.text).join('\n\n'),'Prompts copied');
  mainEl.querySelectorAll('.copy').forEach(b=>b.onclick=()=>copyText(msgs[+b.dataset.i].text||'','Copied'));
}

/* ---- Wire up ---- */
projectList().forEach(p=>{ const o=document.createElement('option'); o.value=o.textContent=p; projectEl.appendChild(o); });
searchEl.oninput=()=>{ renderList(); if(active!==null) renderConv(); };
projectEl.onchange=renderList; sortEl.onchange=renderList;
promptsOnlyEl.onchange=()=>{ if(active!==null) renderConv(); };
$('expMd').onclick=()=>download('claude_prompts.md',allPromptsMarkdown(),'text/markdown');
$('expCsv').onclick=()=>download('claude_prompts.csv',allPromptsCSV(),'text/csv');
$('expJson').onclick=()=>download('claude_sessions.json',JSON.stringify(SESSIONS,null,2),'application/json');

document.addEventListener('keydown',e=>{
  if(['INPUT','SELECT','TEXTAREA'].includes(e.target.tagName)) return;
  if(e.key!=='ArrowDown' && e.key!=='ArrowUp') return;
  e.preventDefault(); if(!filtered.length) return;
  let pos=filtered.findIndex(s=>SESSIONS.indexOf(s)===active);
  pos = e.key==='ArrowDown' ? Math.min(pos+1,filtered.length-1) : Math.max(pos-1,0);
  if(pos<0) pos=0;
  active=SESSIONS.indexOf(filtered[pos]); renderList(); renderConv();
  const el=listEl.querySelector('.item.active'); if(el) el.scrollIntoView({block:'nearest'});
});

renderList();
</script>"""


def _svg_linechart(points, width=600, height=120):
    if not points:
        return "<p style='color:var(--muted)'>No data.</p>"
    pad_l, pad_r, pad_t, pad_b = 40, 10, 10, 24
    vals = [v for _, v in points]
    max_v = max(vals) or 1
    n = len(points)
    def px(i): return pad_l + i * (width - pad_l - pad_r) / max(n - 1, 1)
    def py(v): return pad_t + (1 - v / max_v) * (height - pad_t - pad_b)
    coords = [(px(i), py(v)) for i, (_, v) in enumerate(points)]
    poly = " ".join(f"{x:.1f},{y:.1f}" for x, y in coords)
    # fill area under line
    fill_pts = (f"{coords[0][0]:.1f},{height-pad_b} " + poly +
                f" {coords[-1][0]:.1f},{height-pad_b}")
    # x-axis labels: show ~6 evenly spaced dates
    labels = []
    step = max(1, n // 6)
    for i in range(0, n, step):
        d = points[i][0][5:]  # MM-DD
        labels.append(f'<text x="{px(i):.1f}" y="{height-4}" text-anchor="middle" '
                      f'fill="var(--muted)" font-size="10">{d}</text>')
    # y-axis max label
    y_label = f'<text x="2" y="{pad_t+8}" fill="var(--muted)" font-size="10">{max_v}</text>'

    return (f'<svg width="{width}" height="{height}" style="display:block;max-width:100%;overflow:visible">'
            f'<polygon points="{fill_pts}" fill="var(--accent)" opacity=".12"/>'
            f'<polyline points="{poly}" fill="none" stroke="var(--accent)" stroke-width="2"/>'
            + y_label + "".join(labels) +
            f'<line x1="{pad_l}" y1="{height-pad_b}" x2="{width-pad_r}" y2="{height-pad_b}" '
            f'stroke="var(--border)" stroke-width="1"/>'
            + "</svg>")


def _svg_activity_heatmap(grid, days=90):
    """grid keys: 'YYYY-MM-DD:H', values: int count. rows=hours, cols=days."""
    from datetime import date, timedelta
    today = date.today()
    dates = [(today - timedelta(days=days - 1 - i)).isoformat() for i in range(days)]
    cell = 14
    gap = 3
    hours = 24
    label_w = 28
    label_h = 16
    w = label_w + days * (cell + gap)
    h = label_h + hours * (cell + gap)
    max_v = max((grid.get(f"{d}:{hr}", 0) for d in dates for hr in range(24)), default=1) or 1

    def color(v):
        if v == 0:
            return "var(--panel2)"
        intensity = min(v / max_v, 1.0)
        # interpolate from muted green to bright accent
        return f"rgba(217,119,87,{0.2 + 0.8*intensity:.2f})"

    parts = [f'<svg width="{w}" height="{h}" style="display:block;max-width:100%;overflow:auto">']
    # hour labels
    for hr in range(0, 24, 2):
        y = label_h + hr * (cell + gap) + cell // 2 + 4
        parts.append(f'<text x="{label_w-4}" y="{y}" text-anchor="end" '
                     f'fill="var(--muted)" font-size="9">{hr:02d}h</text>')
    # cells
    for ci, d in enumerate(dates):
        x = label_w + ci * (cell + gap)
        for hr in range(24):
            y = label_h + hr * (cell + gap)
            v = grid.get(f"{d}:{hr}", 0)
            tooltip = f"{d} {hr:02d}:00 — {v} prompt{'s' if v != 1 else ''}"
            parts.append(
                f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="2" fill="{color(v)}">'
                f'<title>{tooltip}</title></rect>'
            )
        # month label on 1st of month
        if d[8:10] == "01":
            parts.append(f'<text x="{x+cell//2}" y="{label_h-3}" text-anchor="middle" '
                         f'fill="var(--muted)" font-size="9">{d[5:7]}</text>')
    parts.append("</svg>")
    return "".join(parts)


def _svg_hbar(items, width=500, bar_h=22, color="var(--accent)"):
    if not items:
        return "<p style='color:var(--muted)'>No data.</p>"
    max_val = max(v for _, v in items) or 1
    rows = []
    label_w = 160
    bar_area = width - label_w - 60
    total_h = len(items) * (bar_h + 6) + 10
    rows.append(f'<svg width="{width}" height="{total_h}" style="display:block;max-width:100%">')
    for i, (label, val) in enumerate(items):
        y = i * (bar_h + 6) + 4
        bw = int(bar_area * val / max_val)
        safe = label.replace("&", "&amp;").replace("<", "&lt;")[:28]
        rows.append(f'  <text x="{label_w-6}" y="{y+bar_h//2+5}" '
                    f'text-anchor="end" fill="var(--muted)" font-size="12">{safe}</text>')
        rows.append(f'  <rect x="{label_w}" y="{y}" width="{bw}" height="{bar_h}" '
                    f'rx="4" fill="{color}" opacity=".85"/>')
        rows.append(f'  <text x="{label_w+bw+6}" y="{y+bar_h//2+5}" '
                    f'fill="var(--text)" font-size="12">{val:,}</text>')
    rows.append("</svg>")
    return "\n".join(rows)


def _svg_donut(slices, size=160):
    total = sum(v for _, v, _ in slices) or 1
    cx = cy = size / 2
    r_outer = size / 2 - 10
    r_inner = r_outer * 0.55
    angle = -math.pi / 2
    paths = []
    for label, val, color in slices:
        sweep = 2 * math.pi * val / total
        x1 = cx + r_outer * math.cos(angle)
        y1 = cy + r_outer * math.sin(angle)
        x2 = cx + r_outer * math.cos(angle + sweep)
        y2 = cy + r_outer * math.sin(angle + sweep)
        ix1 = cx + r_inner * math.cos(angle + sweep)
        iy1 = cy + r_inner * math.sin(angle + sweep)
        ix2 = cx + r_inner * math.cos(angle)
        iy2 = cy + r_inner * math.sin(angle)
        large = 1 if sweep > math.pi else 0
        d = (f"M{x1:.1f},{y1:.1f} A{r_outer:.1f},{r_outer:.1f} 0 {large},1 {x2:.1f},{y2:.1f} "
             f"L{ix1:.1f},{iy1:.1f} A{r_inner:.1f},{r_inner:.1f} 0 {large},0 {ix2:.1f},{iy2:.1f} Z")
        paths.append(f'<path d="{d}" fill="{color}" opacity=".9"/>')
        angle += sweep
    return (f'<svg width="{size}" height="{size}" style="display:block">'
            + "".join(paths) + "</svg>")


def _build_analytics_tab(analytics: dict, sessions: list) -> str:
    a = analytics

    def card(label, value):
        return (f'<div style="background:var(--panel);border:1px solid var(--border);'
                f'border-radius:14px;padding:18px 22px;min-width:150px;flex:1">'
                f'<div style="color:var(--muted);font-size:10.5px;text-transform:uppercase;'
                f'letter-spacing:1px;font-weight:600">{label}</div>'
                f'<div style="font-size:27px;font-weight:600;margin-top:8px;'
                f'font-family:var(--mono);letter-spacing:-.5px">{value}</div></div>')

    cards = "".join([
        card("Sessions", f"{a['total_sessions']:,}"),
        card("Prompts", f"{a['total_prompts']:,}{_trend_arrow(a['prompts_per_day'])}"),
        card("Est. Input Tokens", _fmt_tokens(a['total_input_tokens'])),
        card("Est. Output Tokens", _fmt_tokens(a['total_output_tokens'])),
        card("Est. Cost (USD)", f"~${a['total_cost_usd']:.2f}"),
    ])

    # Cost by project bar chart (top 10)
    cost_items = sorted(a["cost_by_project"].items(), key=lambda x: x[1], reverse=True)[:10]
    cost_items_fmt = [(proj.split("/")[-1] or proj, round(v, 2)) for proj, v in cost_items]
    cost_chart = _svg_hbar(cost_items_fmt, color="var(--accent)")

    # Tool usage bar chart (top 15)
    tool_items = a["tool_counts"].most_common(15)
    tool_chart = _svg_hbar(tool_items, color="var(--blue)")

    # Token ratio donut
    inp = a["total_input_tokens"]
    out = a["total_output_tokens"]
    donut = _svg_donut([("Input", inp, "var(--blue)"), ("Output", out, "var(--accent)")])
    inp_pct = round(100 * inp / (inp + out)) if (inp + out) else 0

    # Top 10 expensive sessions table with cost-tier left borders
    rows = []
    for s in a["top_expensive"]:
        title = (s["title"] or "")[:40].replace("&", "&amp;").replace("<", "&lt;")
        proj = (s.get("project") or "")[-30:].replace("&", "&amp;").replace("<", "&lt;")
        border_color = _cost_color(s["est_cost_usd"])
        rows.append(
            f'<tr style="border-left:3px solid {border_color}">'
            f'<td style="padding:4px 8px">{title}</td>'
            f'<td style="color:var(--muted);font-size:12px;padding:4px 8px">{proj}</td>'
            f'<td style="padding:4px 8px">{_fmt_tokens(s["input_tokens"]+s["output_tokens"])}</td>'
            f'<td style="padding:4px 8px">~${s["est_cost_usd"]:.3f}</td>'
            f'<td style="color:var(--muted);font-size:12px;padding:4px 8px">{(s["start"] or "")[:10]}</td></tr>'
        )

    # Most expensive day callout
    cost_by_day: dict = {}
    for sess in sessions:
        day = (sess.get("start") or "")[:10]
        if day:
            cost_by_day[day] = cost_by_day.get(day, 0) + sess["est_cost_usd"]
    callout = ""
    if cost_by_day:
        best_day, best_cost = max(cost_by_day.items(), key=lambda x: x[1])
        best_day_count = sum(1 for sess in sessions if (sess.get("start") or "")[:10] == best_day)
        callout = (
            f'<div style="background:rgba(217,119,87,.1);border:1px solid var(--accent);'
            f'border-radius:8px;padding:10px 14px;margin-bottom:16px;font-size:13px">'
            f'Most expensive day: <b>{best_day}</b> — ~${best_cost:.2f} across {best_day_count} session'
            f'{"s" if best_day_count != 1 else ""}</div>'
        )

    table = ("<table style='width:100%;border-collapse:collapse;font-size:13px'>"
             "<thead><tr style='color:var(--muted);font-size:11px;text-align:left'>"
             "<th style='padding:6px 8px'>Session</th><th>Project</th>"
             "<th>Tokens</th><th>Est. Cost</th><th>Date</th></tr></thead>"
             f"<tbody>{''.join(rows)}</tbody></table>")

    section = lambda title, body: (
        f'<div style="margin-bottom:36px"><h3 style="margin:0 0 14px;font-size:15px">{title}</h3>'
        f'{body}</div>'
    )

    disclaimer = ('<p style="color:var(--muted);font-size:11px;margin:0 0 24px">'
                  f'⚠ Estimates only — not real API costs. Method: {a["token_method"]}. '
                  'Pricing: Opus $5/$25 per 1M tokens (input/output).</p>')

    # Insights panel
    def insight_card(key, color_rgb, border, icon, message):
        return (
            f'<div class="insight-card" data-key="{key}" style="'
            f'display:flex;align-items:flex-start;gap:10px;'
            f'background:rgba({color_rgb},0.1);border:1px solid {border};'
            f'border-radius:8px;padding:10px 14px;font-size:13px;'
            f'position:relative;margin-bottom:8px">'
            f'<span style="font-size:16px">{icon}</span>'
            f'<span>{message}</span>'
            f'<button onclick="dismissInsight(\'{key}\',this)" style="'
            f'position:absolute;top:6px;right:8px;background:none;border:none;'
            f'color:var(--muted);cursor:pointer;font-size:16px;line-height:1">&#215;</button>'
            f'</div>'
        )

    avg_cost = a["total_cost_usd"] / max(a["total_sessions"], 1)
    insights = []

    zero_prompt = sum(1 for sess in sessions if sess.get("num_prompts", 0) == 0)
    if zero_prompt:
        insights.append(insight_card(
            "zero_prompt", "224,92,92", "#e05c5c", "&#128308;",
            f"{zero_prompt} tool-only session{'s' if zero_prompt != 1 else ''} (no user prompts)"
        ))

    spiky = [(sess["title"] or "untitled", sess["est_cost_usd"])
             for sess in sessions if avg_cost > 0 and sess["est_cost_usd"] > 3 * avg_cost]
    if spiky:
        worst_title, worst_cost = max(spiky, key=lambda x: x[1])
        mult = round(worst_cost / avg_cost, 1)
        safe_title = worst_title[:40].replace("&", "&amp;").replace("<", "&lt;")
        insights.append(insight_card(
            "cost_spike", "224,92,92", "#e05c5c", "&#128308;",
            f"Cost spike: &#8216;{safe_title}&#8217; cost ~${worst_cost:.2f} ({mult}&times; avg)"
        ))

    long_sessions = sum(1 for sess in sessions
                        if sess.get("duration_seconds") and sess["duration_seconds"] > 21600)
    if long_sessions:
        insights.append(insight_card(
            "long_sessions", "240,180,41", "#f0b429", "&#9888;&#65039;",
            f"{long_sessions} session{'s' if long_sessions != 1 else ''} exceeded 6 hours — possible idle sessions"
        ))

    tool_heavy = [(sess["title"] or "untitled", sum(sess.get("tool_calls", {}).values()))
                  for sess in sessions if sum(sess.get("tool_calls", {}).values()) > 200]
    if tool_heavy:
        worst_tool_title, worst_tool_count = max(tool_heavy, key=lambda x: x[1])
        safe_title = worst_tool_title[:40].replace("&", "&amp;").replace("<", "&lt;")
        insights.append(insight_card(
            "tool_heavy", "240,180,41", "#f0b429", "&#9888;&#65039;",
            f"&#8216;{safe_title}&#8217;: {worst_tool_count:,} tool calls in one session"
        ))

    has_warnings = len(insights) > 0
    if not has_warnings:
        streaks = a.get("streaks", {})
        if streaks.get("current", 0) >= 3:
            insights.append(insight_card(
                "streak", "76,175,125", "#4caf7d", "&#9989;",
                f"Current streak: {streaks['current']} active days"
            ))
        busiest = a.get("busiest_day", "")
        busiest_count = a.get("prompts_per_day", {}).get(busiest[:10] if busiest else "", 0)
        if busiest and busiest_count:
            insights.append(insight_card(
                "best_day", "76,175,125", "#4caf7d", "&#9989;",
                f"Best day: {busiest} with {busiest_count} prompts"
            ))

    insights = insights[:6]
    insights_html = ""
    if insights:
        insights_html = (
            '<div style="margin-bottom:24px">'
            '<h3 style="margin:0 0 10px;font-size:15px">Insights</h3>'
            + "".join(insights)
            + '</div>'
        )

    html = (
        '<div style="overflow-y:auto;padding:24px 32px;flex:1">'
        + disclaimer
        + insights_html
        + f'<div style="display:flex;gap:16px;flex-wrap:wrap;margin-bottom:36px">{cards}</div>'
        + section("Estimated Cost by Project", cost_chart)
        + section("Tool Usage", tool_chart)
        + f'<div style="display:flex;gap:40px;align-items:flex-start;margin-bottom:36px">'
        + f'<div><h3 style="margin:0 0 14px;font-size:15px">Token Ratio</h3>'
        + donut
        + f'<div style="margin-top:8px;font-size:12px;color:var(--muted)">'
        + f'Input {inp_pct}% · Output {100-inp_pct}%</div></div>'
        + f'<div style="flex:1"><h3 style="margin:0 0 14px;font-size:15px">'
        + 'Top 10 Expensive Sessions</h3>' + callout + table + '</div></div>'
        + '</div>'
    )
    return html


def _build_productivity_tab(analytics: dict) -> str:
    a = analytics

    # Prompts per day line chart (last 90 days)
    from datetime import date, timedelta
    today = date.today()
    ppd = a["prompts_per_day"]
    days90 = [((today - timedelta(days=89-i)).isoformat()) for i in range(90)]
    line_points = [(d, ppd.get(d, 0)) for d in days90]
    line_chart = _svg_linechart(line_points)

    # Activity heatmap
    heatmap = _svg_activity_heatmap(a["activity_grid"])
    streaks = a.get("streaks", {})
    cur_streak = streaks.get("current", 0)
    long_streak = streaks.get("longest", 0)
    long_end = streaks.get("longest_end") or ""
    long_end_label = long_end[5:] if long_end else ""
    streak_html = (
        '<div style="display:flex;gap:32px;margin-bottom:16px;font-size:13px">'
        f'<div><span style="color:var(--muted)">Current streak:</span> '
        f'<b>{cur_streak} day{"s" if cur_streak != 1 else ""}</b></div>'
        f'<div><span style="color:var(--muted)">Longest streak:</span> '
        f'<b>{long_streak} day{"s" if long_streak != 1 else ""}</b>'
        + (f' <span style="color:var(--muted);font-size:11px">(ending {long_end_label})</span>' if long_end_label else "")
        + '</div></div>'
    )

    # Busiest projects bar chart
    proj_items = sorted(a.get("prompts_by_project", {}).items(), key=lambda x: x[1], reverse=True)[:10]
    proj_items_fmt = [(p.split("/")[-1] or p, v) for p, v in proj_items]
    proj_chart = _svg_hbar(proj_items_fmt, color="var(--green)")

    # Prompt length histogram
    buckets = a["prompt_length_buckets"]
    bucket_items = [("<50", buckets["<50"]), ("50-200", buckets["50-200"]),
                    ("200-500", buckets["200-500"]), ("500+", buckets["500+"])]
    len_chart = _svg_hbar(bucket_items, color="var(--blue)")

    # Duration stats
    ds = a["duration_stats"]
    def fmt_dur(secs):
        if secs is None: return "n/a"
        h, r = divmod(int(secs), 3600)
        m = r // 60
        return f"{h}h {m:02d}m" if h else f"{m}m"
    dur_html = ""
    if ds:
        dur_html = (
            '<div style="display:flex;gap:24px;flex-wrap:wrap;margin-bottom:8px">'
            + "".join(
                f'<div><div style="color:var(--muted);font-size:11px">{lbl}</div>'
                f'<div style="font-size:18px;font-weight:600">{fmt_dur(ds.get(key))}</div></div>'
                for lbl, key in [("Avg Duration","avg"),("Median","median"),
                                  ("Longest","longest"),("Shortest","shortest")]
            ) + '</div>'
        )

    # Prompt clusters table
    clusters = a["prompt_clusters"]
    if clusters:
        cluster_rows = "".join(
            f'<tr><td style="font-weight:600;padding:6px 8px">{c["count"]}</td>'
            f'<td style="color:var(--muted);font-size:12px;padding:6px 8px">'
            f'{c["example"].replace("&","&amp;").replace("<","&lt;")[:120]}...</td></tr>'
            for c in clusters[:20]
        )
        cluster_html = ("<table style='width:100%;border-collapse:collapse;font-size:13px'>"
                        "<thead><tr style='color:var(--muted);font-size:11px;text-align:left'>"
                        "<th style='padding:6px 8px'>Count</th><th>Example prompt</th></tr></thead>"
                        f"<tbody>{cluster_rows}</tbody></table>")
    else:
        cluster_html = "<p style='color:var(--muted)'>No repeated patterns found (need 3 or more similar prompts).</p>"

    section = lambda title, body: (
        f'<div style="margin-bottom:36px"><h3 style="margin:0 0 14px;font-size:15px">{title}</h3>'
        f'{body}</div>'
    )

    return (
        '<div style="overflow-y:auto;padding:24px 32px;flex:1">'
        + section("Prompts Per Day (last 90 days)", line_chart)
        + section("Activity Heatmap (hour x day, last 90 days)", streak_html + heatmap)
        + section("Busiest Projects by Prompt Count", proj_chart)
        + section("Prompt Length Distribution", len_chart)
        + section("Session Duration", dur_html or "<p style='color:var(--muted)'>No duration data.</p>")
        + section("Repeated Prompt Patterns", cluster_html)
        + '</div>'
    )


def build_html(sessions: list, analytics: dict) -> str:  # analytics used in Tasks 5+
    data = json.dumps(sessions, ensure_ascii=False)
    data = (data.replace("<", "\\u003c").replace(">", "\\u003e")
                .replace("&", "\\u0026")
                .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029"))

    total_prompts = sum(s["num_prompts"] for s in sessions)
    generated = datetime.now().strftime("%Y-%m-%d %H:%M")

    history_tab = (
        _HTML_TAB_SHELL_OPEN.replace("{id}", "history").replace("{active}", " active") +
        _HISTORY_HTML
            .replace("__SESSION_COUNT__", str(len(sessions)))
            .replace("__PROMPT_COUNT__", str(total_prompts))
            .replace("__GENERATED__", generated) +
        f"<script>const SESSIONS={data};</script>" +
        _HISTORY_JS +
        _HTML_TAB_SHELL_CLOSE
    )

    analytics_tab = (
        _HTML_TAB_SHELL_OPEN.replace("{id}", "analytics").replace("{active}", "") +
        _build_analytics_tab(analytics, sessions) +
        _HTML_TAB_SHELL_CLOSE
    )

    productivity_tab = (
        _HTML_TAB_SHELL_OPEN.replace("{id}", "productivity").replace("{active}", "") +
        _build_productivity_tab(analytics) +
        _HTML_TAB_SHELL_CLOSE
    )

    return (_HTML_HEAD + history_tab + analytics_tab + productivity_tab + _HTML_FOOT)


def main():
    ap = argparse.ArgumentParser(description="Claude Code session insights.")
    ap.add_argument("--version", action="version",
                    version=f"claude-code-insights {__version__}")
    ap.add_argument("--dir",      default=str(Path.home() / ".claude" / "projects"))
    ap.add_argument("--out",      default="claude_insights.html")
    ap.add_argument("--open",     action="store_true")
    ap.add_argument("--cli-only", action="store_true", dest="cli_only")
    args = ap.parse_args()

    projects_dir = Path(args.dir).expanduser()
    if not projects_dir.exists():
        print(f"Error: projects directory not found: {projects_dir}", file=sys.stderr)
        sys.exit(1)

    sessions = collect_sessions(projects_dir)
    if not sessions:
        print(f"Error: no sessions found in {projects_dir}", file=sys.stderr)
        sys.exit(1)

    analytics = compute_analytics(sessions)
    if not args.cli_only:
        out = Path(args.out).expanduser()
        out.write_text(build_html(sessions, analytics), encoding="utf-8")
        if args.open:
            webbrowser.open(out.resolve().as_uri())
    print_cli_summary(analytics, out_path="" if args.cli_only else args.out)


if __name__ == "__main__":
    main()
