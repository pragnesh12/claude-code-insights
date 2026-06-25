# claude-code-insights

A local, single-command tool that turns your **Claude Code** session history into
a browsable dashboard with token/cost analytics and productivity insights.

It reads the `.jsonl` transcripts Claude Code already stores under
`~/.claude/projects/`, builds a self-contained `claude_insights.html` you can open
in any browser, and prints a quick summary to your terminal.

> **Unofficial.** This project is not affiliated with, sponsored by, or endorsed
> by Anthropic. "Claude" and "Claude Code" are trademarks of Anthropic.
> All cost figures are **estimates**, not real API charges.

## Features

- **History** — search and filter every session; view full conversations; export
  one session or all of them to Markdown, CSV, JSON, HTML, or plain text.
- **Analytics** — estimated token usage and cost, cost-by-project and tool-usage
  charts, input/output token ratio, your most expensive sessions, and automatic
  insights (cost spikes, tool-heavy or very long sessions, streaks).
- **Productivity** — prompts-per-day trend, an hour-by-day activity heatmap,
  current/longest streaks, busiest projects, prompt-length distribution, session
  durations, and clustering of repeated prompt patterns.

Everything runs **100% locally** — nothing is uploaded anywhere.

## Install

```bash
pipx install claude-code-insights
# or
uvx claude-code-insights
# or, into the current environment
pip install claude-code-insights
```

For more accurate token counts (uses `tiktoken`):

```bash
pipx install "claude-code-insights[tokens]"
```

## Usage

```bash
claude-insights              # write claude_insights.html + print a summary
claude-insights --open       # also open the report in your browser
claude-insights --cli-only   # terminal summary only, skip the HTML
claude-insights --dir PATH   # use a custom projects directory
claude-insights --out FILE   # custom HTML output filename
claude-insights --version
```

You can also run it as a module: `python3 -m claude_insights --open`.

## Privacy

The generated HTML embeds your prompts and responses, which may contain file
paths, code, and secrets. Review the file before sharing it with anyone.

## Development

```bash
git clone https://github.com/pragnesh12/claude-code-insights
cd claude-code-insights
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[tokens]"
claude-insights --help
```

## License

[MIT](LICENSE)
