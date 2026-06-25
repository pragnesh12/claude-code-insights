# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [0.1.0] - 2026-06-25

### Added
- Initial public release.
- History tab: searchable, filterable session browser with per-session and
  bulk export (Markdown, CSV, JSON, HTML, plain text).
- Analytics tab: estimated token usage and cost, cost-by-project and tool-usage
  charts, token-ratio donut, top expensive sessions, and dismissable insights.
- Productivity tab: prompts-per-day chart, activity heatmap, streaks, busiest
  projects, prompt-length distribution, session duration stats, and repeated
  prompt-pattern clustering.
- CLI summary output and `--version` flag.
- Optional `tiktoken` extra (`pip install "claude-code-insights[tokens]"`) for
  more accurate token counts.
