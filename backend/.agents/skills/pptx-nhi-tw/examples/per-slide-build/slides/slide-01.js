"use strict";
const theme = require("../lib/theme");
const { txt, addHeader, addCitationPlaceholder } = require("../lib/helpers");

// One content slide per module. Declare the evidence block IDs the slide relies on.
module.exports = function build(pptx) {
  const slide = pptx.addSlide();
  addHeader(slide, "健保重點概覽");
  txt(slide, "示範：以單一檔案維護一張投影片。", { x: theme.layout.margin, y: 1.6, w: 8, h: 1, fontSize: 24 });
  addCitationPlaceholder(slide);
};
module.exports.citations = ["example-block-1"];
