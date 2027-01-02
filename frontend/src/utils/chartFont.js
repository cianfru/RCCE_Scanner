// Charts draw on a canvas, which keeps the fallback font it was first drawn with. Load the app's font, then tell the chart.
import { T } from "../theme.js";

export const CHART_FONT = T.mono;

export function keepChartFont(chart) {
  if (typeof document === "undefined" || !document.fonts?.load) return;
  const spec = `12px ${CHART_FONT}`;
  if (document.fonts.check(spec)) return;
  document.fonts.load(spec).then(() => {
    // Off and on again: the same name alone would not make the chart measure its scale anew.
    try { chart.applyOptions({ layout: { fontFamily: "sans-serif" } }); chart.applyOptions({ layout: { fontFamily: CHART_FONT } }); } catch { /* the chart is gone */ }
  }, () => {});
}
