# Notes for AI agents

## Account for the tokens a change took

Every commit and pull request made with an AI agent records how many tokens the work took, so the history shows
how much AI work went into each change.

- **Commits**: add an `AI-Usage:` trailer, one line per model, just above the `Co-Authored-By:` line. In Claude
  Code, `scripts/ai-usage.py --since <start>` prints the lines, run before committing. `<start>` is where this
  commit's work began: your own previous commit on the change, by its hash (not HEAD, which someone else may have
  moved past your work since); for the change's first commit, the ISO time you began it, or no `--since` if the
  whole session was this change.
- **Pull requests**: end the description, above the generated-with line, with a `### AI usage` section holding
  `scripts/ai-usage.py --markdown`: the whole session's usage (pass `--since <ISO time>` if the session did
  unrelated work before the change).
- **Several sessions**: a commit or PR whose work spans sessions counts them all: repeat `--session ID` and the
  script adds them up per model.
- **One change per session**: `--since` can only cut off what came before. If unrelated work came in the middle of
  the change, the count can't be split, so write `AI-Usage: unknown` (and `unknown` in the PR section).
- The script names the sessions it counted on stderr; check they are the right ones. When it fails (no transcript,
  one it cannot read, a line that is not JSON) it prints nothing on stdout. Run it again once (a transcript
  may have been mid-write); if it still fails, write `AI-Usage: unknown`, never a guess or a partial count.
- The numbers are the API's own usage counts from the session transcript (subagents included), not estimates.
  Another agent tool reports its own tool's counts in the same form; if it has none, `AI-Usage: unknown`.

`total` is input + cache write + cache read + output. Cache reads are most of it in a long session and cost far
less than the rest; read `output` for how much the agent wrote.
