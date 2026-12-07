"use strict";
const path = require("path");
const { spawnSync } = require("child_process");

// Render the deck to work/rendered/preview/*.png for the author's own visual check.
// Failures are reported but never stop the build: the backend renders its own final images.
function renderAuthorPreview(root, pptxPath) {
  const script = path.join(root, ".agents", "skills", "pptx-nhi-tw", "scripts", "render_slides.py");
  const run = spawnSync("python", [script, pptxPath], { cwd: root, stdio: "inherit" });
  if (run.status !== 0) {
    console.warn("preview rendering failed; inspect the deck another way");
  }
}

module.exports = { renderAuthorPreview };
