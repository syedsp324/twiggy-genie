// Builds public/bowl.html: the Hairline "bowl" figure on a bare page (no bench chrome).
// Colours come from the query string so the host app can match its own card.
import { readFileSync, writeFileSync } from "node:fs";
const kernel = readFileSync(new URL("./kernel.js", import.meta.url), "utf8");
const figure = readFileSync(new URL("./bowl.js", import.meta.url), "utf8");
const html = `<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Twiggy steam bowl</title>
<style>
  html,body{margin:0;height:100%;background:transparent;overflow:hidden}
  #stage{width:100%;height:100%;aspect-ratio:auto}
</style></head>
<body><div id="stage"></div>
<script>${kernel.replace(/<\/script/g, "<\\/script")}</script>
<script>
(() => {
  const q = new URLSearchParams(location.search);
  const root = document.documentElement;
  for (const k of ["plate", "hi", "edge", "mid", "lo"]) {
    const v = q.get(k);
    if (v && /^#?[0-9a-fA-F]{3,8}$/.test(v)) root.style.setProperty("--hairline-" + k, v[0] === "#" ? v : "#" + v);
  }
  window.hairline = (figure) => {
    const stage = document.getElementById("stage");
    HL.inject(document);
    stage.setAttribute("data-hairline", figure.name);
    stage.setAttribute("role", "img");
    stage.setAttribute("aria-label", "A steaming bowl of food");
    const svg = HL.mk("svg", { viewBox: "0 0 400 320", "aria-hidden": "true" }, stage);
    const read = { textContent: "" };
    figure.mount({ stage, svg, read }, figure.range[1]);
    if (q.get("play") === "1") HL.tour(stage, figure.tour || HL.LAP, () => {});
  };
})();
</script>
<script type="module">${figure.replace(/<\/script/g, "<\\/script")}</script>
</body></html>`;
writeFileSync(new URL("../public/bowl.html", import.meta.url), html);
console.log("wrote public/bowl.html", html.length, "bytes");
