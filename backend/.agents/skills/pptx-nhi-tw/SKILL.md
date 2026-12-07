---
name: pptx-nhi-tw
description: Create, edit, inspect, and quality-assure Traditional-Chinese PowerPoint (.pptx/.potx) briefings for Taiwan National Health Insurance (全民健康保險), 健保署, 衛生福利部, and other Taiwanese government healthcare-policy audiences. Use for NHI/健保 policy decks, government briefings, template-based slide work, and evidence-traceable zh-TW presentations.
---

# NHI Taiwan PPTX

Create formal, editable, Traditional-Chinese policy briefings. Keep the final artifact at `output/presentation.pptx`.

## Non-negotiable visual identity

- Use a light theme across the entire deck: white, off-white, or very light neutral surfaces with restrained NHI blue/green accents. Do not introduce dark-theme slides or dark title-page backgrounds.
- The first slide must include exactly one unmodified official NHI logo from `assets/nhi_logo_large.png` or `assets/nhi_logo_small.png`. Prefer the large logo when horizontal space permits; use the small seal for compact layouts. Preserve aspect ratio, transparency, colors, and clear space. Never redraw, recolor, crop, stretch, or synthesize the logo.
- Treat the title slide as a deliberate cover, not a content slide: clear title hierarchy, generous whitespace, readable date/office metadata, and no decorative element competing with the logo.
- Keep typography, grid, margins, palette, icon/chart treatment, and information density coherent from cover through conclusion.
- Ground the visual design in the bundled examples: read `references/reference-style.md` and inspect the selected family's preview in `slides_reference/previews/` before authoring. Default to the teal policy-briefing family; follow an explicitly supplied template or user-selected reference instead when present. Use the examples' visual grammar, not their facts, speakers, dates, photographs, or logos.

## Author workflow

1. Treat `work/evidence.json` as the frozen, authoritative factual source. Do not open original source documents or extraction chunks, and do not modify the EvidenceStore. Referenced source images are available under `work/extracted/assets/`.
2. Read `references/nhi-zh-tw.md` and `references/reference-style.md` before drafting. Choose one reference family, inspect its bundled preview, and select layouts by the evidence relationships (trend, comparison, care pathway, or policy architecture). Reference PDFs are design references only and are exempt from the restriction on opening original factual source documents; they cannot supply claims or citations. Read `references/generation-gotchas.md` before generating, and `references/template-editing.md` before modifying a template.
3. Design the narrative and generate or edit `output/presentation.pptx`. The requested slide count means content slides: create exactly that many, then append one final slide titled exactly `參考資料`. After building the deck, write `work/slide_citations.json` as `{"slides":{"3":["<evidence block id>"],"6":["<id>","<id>"]}}`: keys are one-based content-slide numbers and values are IDs from `work/evidence.json`, ordered by first use on that slide. List at least one ID for each content slide with factual claims, figures, or charts; omit the cover and section dividers without claims. On every cited slide, place one text box whose entire text is exactly `{{CITATION}}`, positioned and styled as the footer. The final references slide contains only its `參考資料` title and one text box whose entire text is exactly `{{REFERENCES}}`, styled as the entries: no captions, notes, summaries, or explanatory sentences. The backend fills both placeholders from frozen evidence. Never type citation text, source names, locators, or `[N]` markers anywhere. Never expose block IDs, hashes, `EvidenceStore`, or `work/evidence.json` in the delivered deck. Do not create or write speaker notes: the delivered PPTX must contain no `ppt/notesSlides/` parts.
3a. Write the deck source in this per-slide layout under `work/author_src/` and generate the PPTX only by running `node work/author_src/build.js`: `build.js` (orchestrator), `lib/theme.js`, `lib/helpers.js`, `lib/preview.js` (author preview rendering), and `slides/slide-01.js` ... `slides/slide-NN.js` (two-digit zero padding, one module per content slide, `module.exports = function build(pptx, ctx) {...}`). Each slide module sets `module.exports.citations = ["<evidence block id>", ...]`; `build.js` collects them into `work/slide_citations.json` and itself appends the final `參考資料` slide. Later correction rounds can only edit the modules of slides still under review, and `build.js` and `lib/` become read-only, so put slide-specific code in the slide module. See `examples/per-slide-build/` for a runnable example.
4. Give every chart a descriptive title that names what it shows, and put units on the relevant axis label. The title must be set on the chart object itself, not left to a slide heading placed above it: for `addChart()`, pass `showTitle: true` and `title` in the chart's own options. Keep simple bar, column, line, pie, and ordinary stacked charts editable with `addChart()`. Render combination or dual-axis charts, heatmaps, dense annotations, and a native chart that remains visually incorrect after one correction as a PNG from exact source-backed values. Use `scripts/render_chart_image.js --input` for its built-in bar/line layouts and `--svg` for a self-contained custom SVG such as a heatmap or dual-axis chart. Supply the image's intended PowerPoint width and height to the renderer, use the same dimensions with `addImage()`, and create the PNG in `work/images/`. Rasterize only the chart and keep surrounding text and citations editable.
5. Render the complete deck with the backend-compatible pipeline below. Compare the cover, one data slide, and one policy diagram against the chosen reference preview, checking headline hierarchy, visual density, color roles, and recurring header/footer placement. Inspect the sequence and every slide for clipping, overlap, unreadable text, weak hierarchy, inconsistent layout, and visual defects. Fix problems and regenerate and render the deck until the candidate is visually sound. The backend inserts citation text after your attempt; the author preview will still show placeholders. PptxGenJS writes empty notes parts even when `slide.addNotes()` is never called; the backend strips the entire notes graph and other unreferenced parts from every attempt before validation, so you never need to run `clean.py` yourself. Never re-serialize PPTX package XML with `ElementTree` (or any tool that invents its own namespace prefixes), and never hand-edit `[Content_Types].xml`, `ppt/presentation.xml`, or any other package part directly: doing so renames namespace prefixes and drops declarations LibreOffice needs, making the deck unreadable. The backend owns package cleanup.

   ```bash
   python .agents/skills/pptx-nhi-tw/scripts/render_slides.py output/presentation.pptx
   ```

6. Finish with exactly one `work/rendered/preview/slide-<number>.png` per slide for your own inspection. The bundled renderer accepts `pdftoppm`'s padded names, writes canonical unpadded names, removes stale previews, and records non-authoritative diagnostics in `work/rendered/preview/render_metadata.json`. The backend independently creates `work/rendered/final/` from the PPTX after deterministic validation; never create or edit that directory.

The backend owns deterministic validation, `content_check.json`, `deck_snapshot.json`, semantic review, retry decisions, and publication. Do not create or edit those artifacts.

## Bundled commands

The validation scripts remain bundled for backend use. The author must not generate validator-owned reports.

- `scripts/thumbnail.py`, `scripts/add_slide.py`, `scripts/clean.py`, and `scripts/office/` retain the authorized upstream PPTX tooling. Pass a named thumbnail prefix; the backend runs `clean.py` after every author attempt, so you do not need to invoke it.
- Content and report validators use Python’s ZIP/XML support and do not depend on MarkItDown. MarkItDown remains useful for human text review.
- Use the visual-inspection guidance in `references/qa.md`; ignore its legacy report-writing steps because reports are now backend-owned.

## References

- `references/reference-style.md` — reference PDF catalog, visual families, reusable layouts, and comparison criteria; read for every new deck.
- `references/generation-gotchas.md` — PPTXGenJS, native charts, and CJK layout constraints.
- `references/nhi-zh-tw.md` — terminology, official register, ROC calendar, and typography.
- `references/template-editing.md` — safe template analysis and OOXML editing.
- `references/qa.md` — author visual-review procedure and backend artifact ownership.
