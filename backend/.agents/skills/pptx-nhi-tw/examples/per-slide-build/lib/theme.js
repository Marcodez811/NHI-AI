"use strict";
// Colours (six-digit hex without #), fonts, and layout constants shared by every slide.
module.exports = {
  colors: { ink: "1F2937", accent: "0F766E", muted: "6B7280", background: "FFFFFF" },
  fontFace: process.env.PPTX_CJK_FONT || "Noto Sans CJK TC",
  layout: { width: 13.333, height: 7.5, margin: 0.6 },
};
