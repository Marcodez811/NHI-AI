"use strict";
const theme = require("../lib/theme");
const { txt, addHeader, addCitationPlaceholder } = require("../lib/helpers");

module.exports = function build(pptx) {
  const slide = pptx.addSlide();
  addHeader(slide, "後續行動");
  const bullets = ["修改某張投影片時，只編輯它自己的檔案", "共用函式需要調整時，在投影片檔內寫區域輔助函式"];
  txt(slide, bullets.map((text) => ({ text, options: { bullet: true, breakLine: true } })), {
    x: theme.layout.margin, y: 1.6, w: 10, h: 3, fontSize: 22, valign: "top",
  });
  addCitationPlaceholder(slide);
};
module.exports.citations = ["example-block-1", "example-block-2"];
