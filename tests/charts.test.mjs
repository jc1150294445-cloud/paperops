// Optional native ES module checks. No packages or frontend build needed.
import { test } from "node:test";
import assert from "node:assert/strict";
import { parseMetric, seriesFor, renderChart } from "../frontend/charts.js";

test("preserves significance and excludes thresholds, counts and missing metrics", () => {
  assert.deepEqual(parseMetric("2.31% (ns)"), {value: 2.31, unit: "%", raw: "2.31% (ns)"});
  assert.equal(parseMetric("-2e-2 ms").value, -0.02);
  assert.equal(parseMetric("0").value, 0);
  for (const raw of [true, null, "", "7/10", ">=8h", "completed", "NaN", Infinity, "1e999"]) {
    assert.equal(parseMetric(raw), null);
  }
});

const runs = [
  {id: 3, run_code: "A", metrics: {val: {error: "20%"}, time: "2s", x: 0}},
  {id: 4, run_code: "B", metrics: {val: {error: "17%"}, time: "2ms", x: null}},
  {id: 5, run_code: "C", metrics: {val: {error: 13}, "val › error": "11%"}},
];

test("matches exact nested keys and units without filling missing values", () => {
  const groups = seriesFor(runs);
  assert.equal(groups.length, 6);
  assert.deepEqual(groups[0].rows.map(r => r.value), [20, 17]);
  assert.deepEqual(groups.find(g => g.label === "x").rows.map(r => r.value), [0]);
});

test("baseline is reversible and percentage differences use points", () => {
  const root = {querySelector: () => null};
  renderChart(root, runs, "1");
  assert.match(root.innerHTML, /-3 个百分点/);
  root.onchange({target:{value:"1", hasAttribute:key => key === "data-base", getAttribute:() => "基线实验"}});
  assert.match(root.innerHTML, /\+3 个百分点/);
  renderChart(root, runs, "");
  assert.doesNotMatch(root.innerHTML, /plot-line/);
});

test("escapes labels and preserves nonnumeric experiment details", () => {
  const root = {};
  renderChart(root, [{run_code:"<img>", id: 1, metrics: {note:"<script>test</script>", threshold:">=8h"}}], "1");
  assert.doesNotMatch(root.innerHTML, /<script>|<img>/);
  assert.match(root.innerHTML, /&gt;=8h/);
  assert.doesNotMatch(root.innerHTML, /plot-line/);
});
