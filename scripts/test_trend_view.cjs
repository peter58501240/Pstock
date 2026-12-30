const test=require("node:test");
const assert=require("node:assert/strict");
const html=require("node:fs").readFileSync(require("node:path").join(__dirname,"..","index.html"),"utf8");
const start=html.indexOf("function dateMs(");
const code=html.slice(start,html.indexOf("function calcMA(",start));
function view(range){
  const listeners={};
  const chart={layout:{xaxis:{range}},dataset:{},addEventListener:(key,fn)=>{listeners[key]=fn;}};
  const bars=["2026-12-01","2026-12-02","2026-12-28","2026-12-29"].map(date=>({date}));
  const plotly={relayout(_,patch){
    if(patch["xaxis.range"])chart.layout.xaxis.range=patch["xaxis.range"];
  }};
  return new Function("$","currentTrendBars","Plotly","listeners",code+
    ";scheduleTrendAutoscale=()=>{};bindTrendPinch();return {currentXRange,trendViewRange,visibleTrendBars,zoomTrend,trendAxisMs,listeners};"
  )(()=>chart,bars,plotly,listeners);
}
const input=["2026-12-01 04:00:00","2026-12-29 04:00:00"];
for(const zone of ["Asia/Taipei","UTC","America/New_York"]){
  test(zone+": local settings cannot move candles on redraw, zoom or pinch",async t=>{
    const old=process.env.TZ;
    t.after(()=>{if(old===undefined)delete process.env.TZ;else process.env.TZ=old;});
    process.env.TZ=zone;
    const v=view(input);
    assert.deepEqual(v.currentXRange(),[Date.UTC(2026,11,1,4),Date.UTC(2026,11,29,4)]);
    assert.deepEqual(v.visibleTrendBars().map(b=>b.date),["2026-12-02","2026-12-28","2026-12-29"]);
    assert.equal(v.trendAxisMs("2026-12-01T12:00:00+08:00"),Date.UTC(2026,11,1,4));
    await v.zoomTrend(0.5);
    assert.deepEqual(v.trendViewRange(),["2026-12-08T04:00:00.000Z","2026-12-22T04:00:00.000Z"]);
    const gesture=x=>({touches:[{clientX:0,clientY:0},{clientX:x,clientY:0}],preventDefault(){}});
    v.listeners.touchstart(gesture(100));
    v.listeners.touchmove(gesture(50));
    assert.deepEqual(v.trendViewRange(),["2026-12-01T04:00:00.000Z","2026-12-29T04:00:00.000Z"]);
  });
}
test("drag endpoints retain sub-millisecond precision without sharing the layout array",()=>{
  const range=["2026-12-02 06:00:55.3485","2026-12-25 11:46:31.3485"];
  const v=view(range);
  assert.deepEqual(v.trendViewRange(),range);
  assert.notEqual(v.trendViewRange(),range);
  assert.equal(v.currentXRange()[0],Date.UTC(2026,11,2,6,0,55,348));
});
