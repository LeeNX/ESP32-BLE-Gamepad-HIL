# Notes for AI agents

## Account for the tokens a change took

Every commit and pull request made with an AI agent records how many tokens the work took, so the history shows
how much AI work went into each change.

- **Commits**: add an `AI-Usage:` trailer, one line per model, just above the `Co-Authored-By:` line. In Claude
  Code, `scripts/ai-usage.py --since HEAD` prints the lines for the work since the last commit (run it before
  committing, so HEAD is still the previous commit). For the change's first commit, count from when work on the
  change began instead: no `--since` if the whole session was this change, else `--since <ISO time it began>`.
  HEAD may be older than that (unrelated work in the session would be counted) or newer (someone else committed
  while the change was under way, and work before it would be lost).
- **Pull requests**: end the description, above the generated-with line, with a `### AI usage` section holding
  `scripts/ai-usage.py --markdown`: the whole session's usage (pass `--since <ISO time>` if the session also did
  unrelated work earlier).
- The script names the session it counted on stderr; check it is this one. A failure (no transcript, or one it
  cannot read) prints nothing on stdout, so an empty or partial count never lands in a commit.
- The numbers are the API's own usage counts from the session transcript (subagents included), not estimates.
  Another agent tool reports its own tool's counts in the same form; if it has none, write
  `AI-Usage: unknown` rather than guessing.
- Work spread over several sessions: add each session's lines (`--session ID`) in the PR's section.

`total` is input + cache write + cache read + output. Cache reads are most of it in a long session and cost far
less than the rest; read `output` for how much the agent wrote.
