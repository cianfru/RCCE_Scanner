// Hyperliquid artwork too large to ship as SVG (refresh_token_logos.py skips anything over 256 KB:
// traced drawings of 0.3-2 MB) becomes a 96 px PNG, enough for the largest icon (36 px) on a 2x screen.
// The SVG is drawn inside an <img> in a blank page, so nothing in it runs.
//
//   node scripts/rasterize_logos.mjs AERO/USDT=AERO KNEIRO/USDT=NEIRO ...
//
// Each argument is the Reflex market symbol, "=", and Hyperliquid's artwork name (as the refresh
// script prints them). Needs Playwright (PLAYWRIGHT_PATH points at it when not installed locally).
import { createHash } from "node:crypto";
import { createRequire } from "node:module";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require(process.env.PLAYWRIGHT_PATH || "playwright");
const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const MANIFEST = join(ROOT, "frontend/src/data/tokenLogos.json");
const PX = 96;

const pairs = process.argv.slice(2).map(a => a.split("=")).filter(p => p.length === 2 && p[0] && /^[A-Za-z0-9_]+$/.test(p[1]));
const manifest = JSON.parse(readFileSync(MANIFEST, "utf8"));
const browser = await chromium.launch();
const page = await browser.newPage({ viewport: { width: PX, height: PX }, deviceScaleFactor: 1 });
for (const [symbol, name] of pairs) {
  const source = `https://app.hyperliquid.xyz/coins/${name}.svg`;
  const res = await fetch(source);
  const type = res.headers.get("content-type") || "";
  if (!res.ok || !type.includes("image/svg+xml")) { console.log(`${symbol}: no SVG at ${source}`); continue; }
  const svg = Buffer.from(await res.arrayBuffer());
  await page.setContent(`<html><body style="margin:0;background:transparent">
    <img id="a" width="${PX}" height="${PX}" style="display:block;object-fit:contain" src="data:image/svg+xml;base64,${svg.toString("base64")}"></body></html>`);
  const ok = await page.evaluate(() => new Promise(done => {
    const img = document.getElementById("a");
    if (img.complete) return done(img.naturalWidth > 0);
    img.onload = () => done(true); img.onerror = () => done(false);
  }));
  if (!ok) { console.log(`${symbol}: the SVG did not draw`); continue; }
  const png = await page.screenshot({ omitBackground: true, clip: { x: 0, y: 0, width: PX, height: PX } });
  const file = `${createHash("sha256").update(png).digest("hex").slice(0, 16)}.png`;
  writeFileSync(join(ROOT, "frontend/public/token-logos", file), png);
  manifest[symbol] = { source, src: `/token-logos/${file}` };
  console.log(`${symbol}: ${Math.round(svg.length / 1024)} KB SVG -> ${Math.round(png.length / 1024)} KB PNG`);
}
await browser.close();
const sorted = Object.fromEntries(Object.keys(manifest).sort().map(k => [k, manifest[k]]));
writeFileSync(MANIFEST, JSON.stringify(sorted, null, 2) + "\n");
