"use strict";
// Orchestrator: loads lib/, builds slides/slide-NN.js in order, appends the references slide,
// writes output/presentation.pptx and work/slide_citations.json, then renders the preview.
// Run from anywhere with: node work/author_src/build.js   (add --no-preview to skip rendering)
const fs = require("fs");
const path = require("path");
const PptxGenJS = require("pptxgenjs");
const theme = require("./lib/theme");
const helpers = require("./lib/helpers");
const { renderAuthorPreview } = require("./lib/preview");

const ROOT = path.resolve(__dirname, "..", "..");
const SLIDES_DIR = path.join(__dirname, "slides");

function slideFiles() {
  return fs.readdirSync(SLIDES_DIR).filter((name) => /^slide-\d{2,}\.js$/.test(name)).sort();
}

function buildSlides(pptx) {
  const files = slideFiles();
  const citations = {};
  files.forEach((name, index) => {
    const build = require(path.join(SLIDES_DIR, name));
    const slideNumber = index + 1;
    build(pptx, { theme, helpers, slideNumber, slideCount: files.length });
    if (Array.isArray(build.citations) && build.citations.length > 0) {
      citations[String(slideNumber)] = build.citations;
    }
  });
  return citations;
}

async function main() {
  const pptx = new PptxGenJS();
  pptx.layout = "LAYOUT_WIDE";
  const citations = buildSlides(pptx);
  helpers.addReferencesSlide(pptx);
  const outputPath = path.join(ROOT, "output", "presentation.pptx");
  fs.mkdirSync(path.dirname(outputPath), { recursive: true });
  await pptx.writeFile({ fileName: outputPath });
  fs.writeFileSync(path.join(ROOT, "work", "slide_citations.json"), JSON.stringify({ slides: citations }));
  if (!process.argv.includes("--no-preview")) {
    renderAuthorPreview(ROOT, outputPath);
  }
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
