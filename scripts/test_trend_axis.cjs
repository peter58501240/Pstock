const test=require("node:test");
const assert=require("node:assert/strict");
const {portfolioDailyCalendar,portfolioDailyPreviousScheduled}=require("../trade-calendar.js");
const html=require("node:fs").readFileSync(require("node:path").join(__dirname,"..","index.html"),"utf8");
const plot=new Function("portfolioDailyCalendar",
  html.slice(html.indexOf("function trendPlotAxis("),html.indexOf("function trendChartShapes("))+
  "return trendPlotAxis;")(portfolioDailyCalendar);

test("July closure and weekend use the last actual session for chart cutoffs",()=>{
  const cutoff=new Function("portfolioDailyCalendar","portfolioDailyPreviousScheduled","portfolioDay","taipeiMinutes",
    html.slice(html.indexOf("function chartCutoff("),html.indexOf("function checkedBars("))+"return chartCutoff();");
  assert.equal(portfolioDailyCalendar("2026-07-10").state,"closed");
  assert.equal(portfolioDailyPreviousScheduled("2026-07-13"),"2026-07-09");
  for(const [day,minute,expected] of [[10,811,9],[11,811,9],[13,809,9],[13,810,13]]){
    assert.equal(cutoff(portfolioDailyCalendar,portfolioDailyPreviousScheduled,()=>"2026-07-"+day,()=>minute),
      "2026-07-"+String(expected).padStart(2,"0"));
  }
});
test("July 10 removes one empty slot without hiding a missing July 9 quote",()=>{
  const x=["2026-07-08","2026-07-09","2026-07-13","2026-07-14"];
  const line={x0:x[0],x1:x[3],y0:10,y1:13};
  const axis=plot(x,[line]);
  assert.deepEqual(axis.rangebreaks[1].values,["2026-07-10"]);
  assert.deepEqual(axis.shapes,[line]);
  const missing=plot([x[0],x[2],x[3]],[line]);
  assert.deepEqual(missing.rangebreaks[1].values,["2026-07-10"]);
  assert.equal(missing.shapes.length,2);
});
const dates=[];
for(let t=Date.parse("2026-09-01");t<=Date.parse("2026-12-29");t+=86400000){
  const day=new Date(t).toISOString().slice(0,10);
  if(portfolioDailyCalendar(day).state==="scheduled")dates.push(day);
}
for(const [y0,anchor,y1] of [[84,102,143.25],[166,148,106.75]]){
  test("trading-day axis passes through Oct 7 at "+anchor,()=>{
    const shape=Object.freeze({x0:dates[0],x1:dates.at(-1),y0,y1});
    const {rangebreaks,shapes}=plot(dates,[shape]);
    assert.deepEqual(shapes,[shape]);
    assert.deepEqual(rangebreaks[0].bounds,["sat","mon"]);
    assert.deepEqual(rangebreaks[1].values,["2026-09-25","2026-09-28","2026-10-09","2026-10-23","2026-10-26","2026-12-25"]);
    const axis=[];
    for(let t=Date.parse(shape.x0);t<=Date.parse(shape.x1);t+=86400000){
      const date=new Date(t),iso=date.toISOString().slice(0,10);
      if(![0,6].includes(date.getUTCDay())&&!rangebreaks[1].values.includes(iso))axis.push(iso);
    }
    assert.deepEqual(axis,dates);
    assert.equal(y0+(y1-y0)*axis.indexOf("2026-10-07")/(axis.length-1),anchor);
  });
}
test("missing quotes adjacent to a holiday keep their slots without changing bar slope",()=>{
  const x=["2026-10-06","2026-10-07","2026-10-12","2026-10-13"];
  const line=Object.freeze({x0:x[0],x1:x[3],y0:110,y1:104});
  const horizontal={...line,y1:110};
  const {rangebreaks,shapes}=plot(x,[line,horizontal]);
  assert.deepEqual(rangebreaks[1].values,["2026-10-09"]);
  assert.deepEqual(shapes.slice(0,3).map(s=>[s.x0,s.y0,s.x1,s.y1]),[
    [x[0],110,x[1],108],[x[1],108,x[2],106],[x[2],106,x[3],104]
  ]);
  assert.equal(shapes[3],horizontal);
});
test("unverified calendar dates are not removed and empty layers remain empty",()=>{
  const r=plot(["2028-01-03","2028-01-05"],[]);
  assert.deepEqual(r,{rangebreaks:[{bounds:["sat","mon"]}],shapes:[]});
});
