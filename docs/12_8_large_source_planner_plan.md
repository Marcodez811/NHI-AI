# Large sources in slides planning — plan (2026-12-08)

## Problem

A slides job with a 220-page news-clipping PDF (`20260518新聞建檔.pdf`, job `e317ab4b…`)
fails at planning:

> frozen evidence has 266151 characters of block text, over the planner's 150000 character limit

Even after the table de-duplication fix (3a822d36), that file is 176,732 characters.

Only the planner has this limit:

| Stage | Runner (today) | How it reads evidence | Size limit |
|---|---|---|---|
| Extraction, authors, reviewer | Codex | reads `work/evidence.json` from disk with shell tools | none |
| Planner, first proposal | `agents` (LiteLLM `gpt-6.2-astra`) | every block pasted into the prompt by `render_compact_evidence` (`backend/app/services/slides/evidence.py:761`) | `agents.limits.planner_max_evidence_chars` = 150k |
| Planner, outline-revision chat | same | same, via `build_planner_evidence_block` (`backend/app/services/slides/planner.py:183`) | same |

The `agents` planner is a plain `agents.Agent` with no tools
(`_build_plain_agent`, `backend/app/services/agentic/sdk_runner.py:288`), so it can only see
what is in its prompt.

## Decisions (agreed 2026-12-08)

1. **Approach: table of contents plus lookup tools.** For large sources, the planner gets a
   short table of contents and tools to search and read full blocks. Nothing is summarised
   away. This is the same pattern as 立院QA's `find_in_attachment` (`backend/app/services/chat/engine.py:567`).
2. **Only when over the limit.** Jobs under `planner_max_evidence_chars` keep today's
   behaviour exactly (full evidence inlined, no tools). The DOCX decks that work today are not affected.
3. **Both planner paths.** The first proposal and the outline-revision chat get the same
   handling. They already share `build_planner_evidence_block`, so the switch lives there.

## Design

### Mode selection

`build_planner_evidence_block(workspace, max_chars)` becomes
`build_planner_evidence(workspace, max_chars) -> PlannerEvidence`:

```python
@dataclass(frozen=True)
class PlannerEvidence:
    prompt_block: str             # full <evidence> block, or the table of contents
    tools: tuple[FunctionTool, ...]  # empty in inline mode
    mode: Literal["inline", "lookup"]
    read_ids: set[str]            # filled by read_evidence calls (lookup mode)
```

- Total block text ≤ `max_chars` → `inline`: today's `render_compact_evidence` output, no tools.
- Over → `lookup`: the table of contents plus two tools (below). It no longer raises.
- Safety cap: if the table of contents itself exceeds `max_chars`, still fail with a clear
  message (for example, thousands of pages). That is the only remaining hard limit.

### Table of contents (lookup mode)

One line per block, in document order, grouped by source:

```
<evidence_index>
[來源: 20260518新聞建檔.pdf]
id=sha256:8f14… | p.91 | 表格 | 賴：健康台灣 AI是倚天劍、屠龍刀 1.健康台灣推動委員會昨舉行…
id=sha256:…     | p.92 | 段落 | …
</evidence_index>
```

- Snippet: the first ~60 characters of the block text, whitespace collapsed. For clipping PDFs
  this is the headline.
- Keep the same hygiene notice as the inline block (`_EVIDENCE_HYGIENE_NOTICE`), and the same rule that
  ids belong only in `evidence_refs`.
- Size estimate for the 220-page file: about 280 blocks × ~110 chars ≈ 30k characters.

### Tools (lookup mode only)

Built per job as closures over the frozen store, so they can only read this job's evidence:

- `search_evidence(query: str, limit: int = 10)`: keyword match over block text. Split
  the query on whitespace, rank by number of terms hit, and return id, source, citation and a
  ~200-character snippet around the first hit. Plain substring matching works for Chinese
  without a tokenizer. If `find_in_attachment`'s matcher fits, reuse it instead of writing
  a second one.
- `read_evidence(ids: list[str])`: full text of up to N blocks per call (budget about 20k
  characters per call). Unknown ids return an error string; nothing is raised. Each id
  returned is added to `read_ids`.

### Citation rule

`post_planning` already rejects `evidence_refs` that do not exist
(`validate_outline_evidence_references`). In lookup mode it also requires every
`evidence_ref` to be in `read_ids`. A planner that saw only a 60-character headline must not
cite that block as support. A violation raises `JobError("planning", …)` naming the
unread ids. The outline-revision chat reports this as an SSE `error` event, the same way as
today's evidence errors.

### Plumbing

- `AgentExecutionRequest` (`backend/app/services/agentic/contracts.py:440`) gets
  `tools: tuple[Any, ...] = ()`.
- `_build_plain_agent` passes `tools=request.tools`. Requests without tools behave exactly
  as before.
- `_execute_planning` (`backend/app/services/agentic/service.py:591`) and the revision
  chat (`backend/app/services/slides/planner.py:183`) call `build_planner_evidence`, put
  `prompt_block` into the prompt and `tools` into the request, then pass `read_ids` to the
  citation check.
- Planner instructions get a lookup-mode paragraph: the evidence is an index, so search and
  read before proposing slides; cite only blocks you have read; and the tool budget.
- Cap tool round-trips with the SDK's `max_turns` (start at 30) so a planner can't loop
  forever. Hitting the cap is a `JobError` with a clear message.
- Tool calls show up as progress events. Check that `_sdk_stream_progress` maps
  function-call events to readable `/dev/agents` timeline entries ("搜尋證據：…", "讀取 3 個證據區塊").

## Tests

- Unit (`backend/tests/services/slides/test_evidence.py` or a new file):
  - Under the limit gives `inline` mode, the same string as today, and no tools (regression guard).
  - Over the limit gives `lookup` mode, an index containing every block id, and two tools.
  - A table of contents over the cap raises `EvidenceError`.
  - `search_evidence` ranks by term hits and returns citations.
  - `read_evidence` returns full text, records `read_ids`, and returns errors for unknown ids.
- Citation rule: an outline citing an unread id is rejected in lookup mode and allowed in inline mode.
- Runner: `_build_plain_agent` passes tools through, and a request without tools builds the same agent as before.
- Revision chat: an oversized job's revision turn uses lookup mode instead of returning `planner_evidence_unavailable`.

## Phases

1. **P1 backend** (one feature commit): mode selection, index, tools, citation rule,
   plumbing, prompts and tests. A good size for a Sonnet agent. Point it at the line ranges
   above; it doesn't need to read whole files.
2. **P2 manual check**: rebuild with docker compose, then re-run the 健康存摺 deck on the
   220-page PDF. Check in `/dev/agents` that the planner searched and read before
   proposing, and that every outline citation resolves. Then run one normal DOCX deck to
   confirm inline mode is unchanged.

## Workaround until this lands

- Upload only the relevant articles or pages, or
- In 模型設定, switch the planner's runner to Codex. Codex reads `evidence.json` from disk,
  so it has no limit, but it's slower and uses a different model.

## Out of scope

- Raising `planner_max_evidence_chars`. It's a dev setting (max 2,000,000), but going past the
  model's context window just moves the failure.
- Summarising sources (the rejected alternative), and changes to authors or the reviewer,
  which already read from disk.
