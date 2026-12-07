"use strict";
const theme = require("./theme");

const CITATION = "{{CITATION}}";
const REFERENCES = "{{REFERENCES}}";

function txt(slide, text, options) {
  slide.addText(text, { fontFace: theme.fontFace, color: theme.colors.ink, margin: 0, ...options });
}

function addHeader(slide, title) {
  const { margin, width } = theme.layout;
  txt(slide, title, { x: margin, y: 0.4, w: width - 2 * margin, h: 0.9, fontSize: 32, bold: true, color: theme.colors.accent });
}

// The backend replaces this placeholder with citations from the slide's declared evidence IDs.
function addCitationPlaceholder(slide) {
  const { margin, width, height } = theme.layout;
  txt(slide, CITATION, { x: margin, y: height - 0.7, w: width - 2 * margin, h: 0.4, fontSize: 12, color: theme.colors.muted });
}

// The final slide: only the exact title and one placeholder box, written by the orchestrator.
function addReferencesSlide(pptx) {
  const slide = pptx.addSlide();
  addHeader(slide, "參考資料");
  const { margin, width, height } = theme.layout;
  txt(slide, REFERENCES, { x: margin, y: 1.5, w: width - 2 * margin, h: height - 2.5, fontSize: 14, color: theme.colors.muted, valign: "top" });
}

module.exports = { txt, addHeader, addCitationPlaceholder, addReferencesSlide };
