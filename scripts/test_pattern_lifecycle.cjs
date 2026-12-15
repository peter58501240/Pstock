// Run from a checkout with: node --test scripts/test_pattern_lifecycle.cjs
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");

// Exercise the same inline code as both charts, without running the ledger or network.
const html = readFileSync(join(__dirname, "..", "index.html"), "utf8");
function section(start, end) {
  const a = html.indexOf("function " + start + "("), b = html.indexOf(end, a);
  assert.ok(a >= 0 && b > a, start);
  return html.slice(a, b);
}
const {scan, trend, pattern, select} = new Function(
  section("calcMA", "async function loadHistory(") +
  section("pClamp", "function patternCurrentRange(") +
  section("buildTrendPatternOverlay", "function updateTrendPatternSummary(") +
  "return {scan:pScanPatterns,trend:buildTrendPatternOverlay,pattern:pOverlay,select:pSelectPatterns}"
)();

const move = [...Array.from({length:33}, (_, i) => 80 + i * .6),
  97,94,90,94,99,104,109,114,120,115,110,105,100,95,97,98,99];
function series(closes, bottom = false) {
  return closes.map((c, i) => {
    const close = bottom ? 200 - c : c;
    const date = new Date(Date.UTC(2026, 0, i + 1)).toISOString().slice(0, 10);
    return {date, open:close, high:close+1, low:close-1, close, volume:100};
  });
}
const reversal = d => d.family === "v_reversal";
const original = d => reversal(d) && d.anchors.map(a => a.i).join(",") === "35,41,46";

for (const bottom of [false, true]) {
  const name = bottom ? "bottom" : "top";
  test(name + ": first confirmation is causal, not today's close or volume", () => {
    const bars = series([...move,93,92,98], bottom);
    assert.ok(!scan(bars.slice(0,49)).detections.some(original));
    assert.equal(scan(bars.slice(0,50)).detections.find(original).trigger.confirmedI, null);
    const first = scan(bars.slice(0,51)).detections.find(original);
    assert.equal(first.trigger.confirmedI, 50);
    bars[52].volume = 10000;
    const held = scan(bars, "confirmed").detections.find(original);
    assert.equal(held.trigger.confirmedI, 50);
    assert.equal(held.lifecycle.knownI, 49);
    assert.equal(held.score, first.score);
    assert.equal(held.lifecycle.turnI, 41);
  });
  test(name + ": wick and equal close survive, strict close invalidates permanently", () => {
    const bars = series([...move,93,92,121,122,93,92], bottom);
    const earlier = scan(bars.slice(0,53));
    assert.equal(earlier.detections.find(original).state, "confirmed");
    const later = scan(bars);
    assert.ok(!later.detections.some(original));
    const failed = later.history.find(original);
    assert.equal(failed.state, "failed");
    assert.equal(failed.lifecycle.failedI, 53);
    assert.equal(failed.trigger.confirmedI, 50);
    assert.equal(trend(bars,{primary:failed}).levels.length, 0);
    assert.equal(pattern(failed,bars).annotations.length, 0);
    scan(series([...move,93], !bottom));
    assert.deepEqual(scan(bars.slice(0,53)), earlier);
  });
}

test("two marginal closes still confirm, an equal close does not", () => {
  const bars = series([...move,94,93.99,93.98]);
  assert.equal(scan(bars.slice(0,52)).detections.find(original).trigger.confirmedI, null);
  assert.equal(scan(bars).detections.find(original).trigger.confirmedI, 52);
});

test("a sustained move retires to history, not a daily breakout or a failure", () => {
  const bars = series([...move,93,92,...Array.from({length:28}, (_,i) => 90-i)]);
  const r = scan(bars);
  assert.ok(!r.detections.some(original));
  const old = r.history.find(original);
  assert.equal(old.state, "historical");
  assert.equal(old.trigger.confirmedI, 50);
  assert.equal(old.lifecycle.failedI, null);
});

test("new independent pivots can form after a failure; overlapping windows do not duplicate them", () => {
  const bars = series([...move,93,92,122,...move,93,92]);
  const r = scan(bars);
  assert.ok(r.history.some(original));
  const fresh = r.detections.filter(d => d.id === 24 && d.anchors.some(a => a.i === 94));
  assert.equal(fresh.length, 1);
  assert.equal(fresh[0].trigger.confirmedI, 103);
});

test("both overlays distinguish the turn from the first confirmation", () => {
  const bars = series([...move,93,92,91]);
  const d = scan(bars).detections.find(original);
  const overlay = trend(bars,{primary:d});
  for (const view of [overlay, pattern(d,bars)]) {
    assert.ok(view.annotations.some(a => a.x === bars[41].date && a.y === 121));
    assert.ok(view.annotations.some(a => a.x === bars[50].date && a.text.includes("首次確認")));
    assert.ok(!view.annotations.some(a => a.x === bars.at(-1).date));
  }
  assert.deepEqual(overlay.levels.map(l => [l.label,l.price]), [["型態確認價",94],["型態失效價",121]]);
});

test("no forced winner on an empty scan", () => {
  assert.equal(scan(series([100,100])).primary, null);
});

test("a recent event outranks a forming structure, not a fresh confirmed reversal", () => {
  const bars = series([...move,93,92]);
  const base = {bars,lastI:51};
  const event = {id:42, family:"false_break", exclusiveKey:"false_break", bias:"bullish",
    score:89, state:"confirmed", anchors:[{i:50}], trigger:{confirmedI:50}};
  const top = scan(bars).detections.find(original);
  const forming = {...top, state:"forming", score:72, trigger:{price:94,confirmedI:null}};
  const ranked = select(base,[forming,event],"all");
  assert.equal(ranked.primary.id,42);
  assert.equal(ranked.secondary.id,24);
  assert.equal(select(base,[top,event],"all").primary.id,24);
  assert.equal(select(base,[forming],"confirmed").primary,null);
});

test("retired gaps and gaps already invalidated by a close do not become primary", () => {
  const bars = series([...move,93,92,98]);
  const gap = {id:31, family:"gap", state:"confirmed", score:86, bias:"bullish",
    anchors:[{i:50}], trigger:{confirmedI:50}, invalidation:{type:"close_below",price:92.5}};
  const prior = {...gap,anchors:[{i:40}],trigger:{confirmedI:40},invalidation:null};
  const result = select({bars,lastI:52},[gap,prior],"all");
  assert.equal(result.primary,null);
  assert.deepEqual(result.history.map(d=>d.state),["failed","historical"]);
});

test("date identity survives a shifted start without merging independent reversals", () => {
  const bars = series([...move,93,92]);
  const top = scan(bars).detections.find(original);
  const shifted = scan(bars.slice(2)).detections.find(d=>d.id===24);
  assert.deepEqual(shifted.anchors.map(a=>a.date),top.anchors.map(a=>a.date));
  assert.equal(shifted.trigger.confirmedI+2,top.trigger.confirmedI);
  const earlier = {...top,anchors:top.anchors.map(a=>({...a,i:a.i-2}))};
  const r = select({bars,lastI:51},[top,{...top,scale:"長期"},earlier],"all");
  assert.equal(r.detections.length,2);
  assert.equal(r.ambiguous,false);
});
