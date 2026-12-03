# 立院QA：回到前一階段（stage rewind）

Status: plan, 2026-12-03. UX decisions and open questions settled with the user.

## Why

Once a stage is confirmed, the only way back today is asking the AI in chat, and some stages have no way back at all:

| Go back to | Today |
|---|---|
| Regenerate the doc with the same outline | ✅ press 產生 Word 文件 again |
| 架構 | ✅ one question at a time (修改 on the card, or ask the AI) |
| 整理 | ⚠️ chat only, and only from the documents already confirmed |
| 資料 | ❌ no way to un-confirm; the card loses its buttons |
| 題目 | ⚠️ chat only; the card has no 編輯 after confirming |

Related bugs this plan also fixes:

1. **Dead end:** files uploaded after 資料 is confirmed can't be cited. `allowed_sources` limits the AI to `documents.used`, yet the prompt tells the AI to ask the user for more material. The upload is then rejected with 「不是這個對話中可用的資料」.
2. **Old versions vanish:** the Word card (`ExportSlot`) only renders at `ready`/`generating`, so un-confirming any outline hides the version list.
3. **No lock while writing:** nothing stops outline, question or evidence edits while the writer job runs. Only the prompt asks the AI not to.
4. **Silent staleness:** re-recording evidence leaves an outline built from the old evidence still confirmed.

## Decisions

| Topic | Decision |
|---|---|
| Entry point | The **stepper**. Clicking a finished step opens a small menu: 「跳到卡片」 / 「回到這一步重做」. The AI also gets a `rewind_stage` tool for when the user asks in chat. |
| Placement | A **fresh card at the bottom of the chat**, posted as a new assistant message. The old card is already compact and read-only (only the newest card of a kind is actionable) and gains a 「已重新開啟」 tag. |
| Later stages | **Keep them, but un-confirm them and mark them stale.** Nothing is deleted when you go back. Deletion happens only on re-confirm, and only for what the change actually invalidates. |
| Doc reroll | A **「重新規劃 ▾」 menu** on the Word card offers 重新產生（同大綱）, 回到架構, 回到整理 and 回到資料. Each opens the same confirm dialog as the stepper. |

## User flows

### A. "The docx is whack" → back to 架構

1. In the Word card, choose 重新規劃 ▾ → 回到架構：調整大綱.
2. A confirm dialog appears (copy below). Choose 確認.
3. Every outline is un-confirmed, with its content kept. A message 「↩ 已回到「架構」」 is posted with fresh outline cards, one per question. The stepper shows 架構 as current.
4. The Word card stays visible with its versions, but 產生 Word 文件 is disabled with the reason 「第 1、3 題大綱待確認」.
5. The user edits cards or asks the AI (「第 2 題簡答改得保守一點」), then confirms each or uses 全部確認.
6. 產生 Word 文件 is enabled again. A new version appears at the top and the old versions stay listed.

### B. Missing data → back to 資料

1. Choose stepper 資料 → 回到「資料」重新選擇, or 重新規劃 → 更換參考資料.
2. A fresh documents card appears with the current selection pre-ticked, plus 上傳檔案 and 確認使用這些資料.
3. The user unticks one file and uploads a new one, then confirms.
4. The backend compares the old and new selections:
   - Evidence that cites a removed document is deleted. Those questions' outlines are un-confirmed and marked 「⚠ 資料已變更」.
   - For added documents, nothing is deleted and no outline is touched yet.
5. An automatic continuation is sent: 「資料已更新（新增：X；移除：Y），請重新整理受影響的題目」. The AI reads the new documents and re-records evidence where they help. **An outline goes stale only when its question's evidence actually changes** (the bug 4 rule: `apply_evidence` un-confirms that outline and marks it 「⚠ 整理已更新」). Questions the new file doesn't affect keep their confirmed outline.

### C. Redo 整理

Choose stepper 整理 → 請 AI 重新整理. Evidence is kept until replaced. Because this is an explicit request to redo, all outlines (or those of the chosen questions) are un-confirmed and marked stale, and a continuation asks the AI to re-read and re-record evidence for every question. For one question, the user asks in chat (「第 2 題重新整理」) and the AI calls `rewind_stage("evidence", [2])`.

### D. Edit 題目

Choose stepper 題目 → 回到「題目」修改. A fresh questions card appears in 編輯 mode. On re-confirm, the existing rules apply: a reworded or removed question loses its evidence and outline, and unchanged questions keep theirs. If a question is **new or reworded**, the documents stage reopens too (selection kept), so the user can add documents for it. Otherwise the flow jumps back to where it was.

### E. Upload while past 資料 (bug 1)

A document uploaded in a 立院QA chat whose 資料 is already confirmed is **added to `documents.used` automatically**. Uploading into this chat is clear intent. A small note under the composer says 「已加入參考資料：X」. The AI can then cite it right away. No outline is marked stale until evidence from it is recorded.

## UI spec

### Stepper menu

```
[✓題目]─[✓資料]─[✓整理]─[●架構]─[完成]
            ┌──────────────────────┐
            │ 跳到資料卡片          │
            │ 回到「資料」重新選擇… │
            └──────────────────────┘
```

- Finished steps open the menu, as a button with a popover (use the existing shadcn DropdownMenu). The current step keeps today's behavior: click scrolls to its card.
- 完成 has no rewind item. While the writer runs, the rewind items are disabled with the tooltip 「AI 正在撰寫，完成後才能回到前面的步驟」.
- Keyboard: the menu opens with Enter/Space and closes with Esc, and focus returns to the step.

### Confirm dialog (one component, copy depends on the stage)

```
┌ 回到「資料」？ ─────────────────────────────┐
│ 參考資料會改為可編輯。                       │
│ 確認新的資料後：                             │
│ • 移除的資料所整理的內容會刪除               │
│ • 受影響題目的大綱需要重新確認               │
│ 目前的 Word 版本都會保留。                   │
│                          [取消] [回到資料]   │
└──────────────────────────────────────────────┘
```

| Stage | Body |
|---|---|
| 題目 | 題目清單會改為可編輯。改寫或刪除的題目，其整理與大綱會清除；新增或改寫題目時會再回到「資料」補充資料。 |
| 資料 | (above) |
| 整理 | AI 會依目前的資料重新整理每一題。所有大綱需要重新確認。 |
| 架構 | 所有大綱會改為待確認，內容保留，可直接修改或請 AI 調整。 |

Every dialog ends with 「目前的 Word 版本都會保留。」 when versions exist.

### Fresh card, old card, timeline marker

```
┌ 參考資料 ─────────────── 已重新開啟 ┐   ← old, compact, read-only
└─────────────────────────────────────┘
  ↩ 已回到「資料」                         ← synthetic assistant message
┌ 參考資料 ─────────────────── 編輯中 ┐   ← new, actionable
│ ☑ 113年點值說明表.pdf                │
│ ☑ 醫管組重要數據.pdf                 │
│ [上傳檔案] [確認使用這些資料]        │
└─────────────────────────────────────┘
```

### Stale outline card

```
┌ 第 2 題大綱 ───── ⚠ 資料已變更，請重新確認 ┐
│ 簡答：…                                     │
│ [確認] [修改] [請 AI 依新資料重擬]          │
└─────────────────────────────────────────────┘
```

- The badge text comes from `stale_reason`: 資料已變更 / 整理已更新 / 題目已修改.
- 請 AI 依新資料重擬 sends a continuation asking the AI to re-propose that outline.
- Confirming or editing the card clears the stale mark.

### Word card (always visible once a version exists)

```
┌ Word 文件 ───────────────────────────────────┐
│ [會期      ] [產生 Word 文件] [重新規劃 ▾]   │
│ 第 1、3 題大綱待確認                          │   ← shown when generate is disabled
│ v3 12/03 15:02            [預覽] [下載]       │
│ v2 12/03 14:20  大綱已變更 [預覽] [下載]       │   ← optional (P3)
└───────────────────────────────────────────────┘
```

- Render rule: `versions.length > 0 || stage in (ready, generating)`.
- 產生 is enabled only at `ready`. Otherwise the reason is shown.
- 重新規劃 ▾ offers 重新產生（同大綱） (enabled at `ready`), 回到架構：調整大綱, 回到整理：重新整理資料 and 回到資料：更換參考資料.
- While generating, all of these are disabled. The outline 修改/確認 buttons and the stepper rewind items are disabled too.

## Backend design

### State (ChatQaWorkspace JSON, no migration if stored as JSON)

- `outline[no].stale_reason: "documents" | "evidence" | "questions" | null`. It is set when an upstream change touches the question, and cleared by confirm, user edit or a new `propose_outline`.
- `documents.confirmed` can go back to false. `documents.used` is kept as the pre-tick selection.
- No new stage values. `recompute_stage` already derives the stage from confirmations. Check: the stage is `documents` while 資料 is unconfirmed even if evidence or outlines exist, and the evidence and outline content survives.

### Endpoint: `POST /chat/sessions/{id}/qa/rewind`

Body: `{ stage: "questions" | "documents" | "evidence" | "outline", question_nos?: int[] }`

1. Return 409 `qa_generation_running` if a writer job is active.
2. Apply the rewind rules:

| stage | Effect now | Effect on re-confirm |
|---|---|---|
| questions | `questions_confirmed=false` | existing `apply_questions` diff; if any question is new or reworded, `documents.confirmed=false` |
| documents | `documents.confirmed=false` (keep `used`) | diff old and new `used`: drop evidence citing removed documents and un-confirm and mark stale (`documents`) those questions' outlines; added documents change nothing until the AI records evidence from them (bug 4 rule) |
| evidence | un-confirm and mark stale (`evidence`) the outlines of `question_nos` (all by default) | n/a; the AI re-records |
| outline | un-confirm the outlines of `question_nos` (all by default), content kept | n/a |

3. Append a **synthetic assistant message** with no model call: content 「↩ 已回到「X」」, plus the fresh cards (`questions_card`, `documents_card` rebuilt from the last suggestions plus the current selection, or one `outline_card` per question). Return the workspace and the new message.
4. For `evidence` and `documents` (after re-confirm), the frontend sends a continuation. The endpoint does not call the model itself.

`documents_card` rebuild: store the last `suggest_documents` candidates in the workspace (`documents.candidates`) so the card can be rebuilt without searching again. Fallback: the current session attachments only.

### Generation lock

Raise `qa_generation_running` while `generation.job_id` is set in: `apply_questions`, `confirm_documents`, `apply_evidence`, `apply_outline`, `confirm_outline`, `confirm_all_outlines` and rewind. The AI tools return the message, so the AI explains it. `revise` already has this check.

### Uploads after confirm (bug 1)

When an attachment becomes READY in a QA session with `documents.confirmed`, append it to `documents.used`. The hook point is the upload, or attachment-ready path, in `app/api/routes/chat.py`. Also KB 「加入」 attachments, so that a later KB picker works the same way.

### Staleness from evidence (bug 4)

`apply_evidence` on a question that has an outline sets `outline.confirmed=false` and `stale_reason="evidence"`.

### AI side

- New tool `rewind_stage(stage, question_nos?)`, with the same function as the endpoint. Its result tells the AI what reopened and what to do next (for example, for evidence: 「請重新整理第 N 題，然後提出大綱」).
- `render_context`: show `資料（尚未確認，使用者正在重新選擇）` and mark stale outlines 「（大綱待重新確認：資料已變更）」.
- SKILL.md:
  - If the user wants to redo an earlier step, call `rewind_stage` rather than continuing.
  - New uploads are usable immediately.
  - Never tell the user to press buttons that are not described.
  - Stale outlines need re-proposal when evidence changed.

## Frontend design

- `lib/api/qa.ts`: add `rewindQa(sessionId, stage, questionNos?)`, plus types for `stale_reason`, `documents.candidates` and the synthetic message.
- `useQaSkill`: `rewind(stage, nos?)` calls the endpoint, merges the returned message into the chat, and fires a continuation for `evidence`.
- `QaStepper`: DropdownMenu on finished steps, the confirm dialog, disabled while generating.
- `QaCards`:
  - `OutlineCard` gets the stale badge and the 請 AI 依新資料重擬 button. 修改 and 確認 are disabled while generating.
  - Old cards get the 「已重新開啟」 tag. The newest-card rule in `ChatMessageList` already decides which card is actionable.
- `ExportSlot`: new render rule, a disabled-reason line, and the 重新規劃 menu.
- Composer note after an auto-added upload.

## Phases (each one is a commit)

1. **Backend core:** generation lock; rewind endpoint and rules; `stale_reason`; synthetic message; `documents.candidates`; uploads auto-added; staleness from evidence; `render_context`; `rewind_stage` tool; SKILL.md. Tests for every rule in the table, the lock, and bug 1 (upload after confirm, then `record_evidence` cites it).
2. **Frontend:** stepper menu and dialog; fresh cards and tags; stale badges; Word card always visible with reasons; 重新規劃 menu; disabled states while generating. Tests in `tests/qaSkill.test.tsx`.
3. **Polish (optional):** 「大綱已變更」 tag per version (store an outline hash on each version); a manual test script in docs.

Implementation: Sonnet agents, one per phase, each told to read only the line ranges they need. Run the backend tests with nvm loaded (see memory).

## Manual test script (after P2)

1. Run a full flow to a Word version.
2. 重新規劃 → 回到架構. Edit Q2, confirm all, generate. v2 should appear and v1 should still be listed.
3. Stepper 資料 → untick one document and upload a new one → confirm. Expect: evidence from the removed document gone, outlines stale, and the AI re-records and re-proposes.
4. During generation, try 修改 on an outline and the stepper rewind. Both should be disabled.
5. Upload a file mid-整理 without rewinding. The AI should be able to cite it.

## Settled questions (2026-12-03)

1. Flow D: when questions are new or reworded, 資料 **reopens automatically**, keeping the selection.
2. Flow B: added documents do **not** mark every outline stale. An outline goes stale only when its question's evidence changes.
3. No undo for a rewind. Confirmed content is kept, so re-confirming restores it.
