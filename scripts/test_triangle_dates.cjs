const test=require("node:test");
const assert=require("node:assert/strict");
const {portfolioDailyCalendar}=require("../trade-calendar.js");
const html=require("node:fs").readFileSync(require("node:path").join(__dirname,"..","index.html"),"utf8");
const section=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
const scan=new Function(section("function calcMA(","async function loadHistory(")+
  section("function pClamp(","function patternCurrentRange(")+";return pScanPatterns;")();
const bars=[];
const prices=[80,89,84,95,90,101,109,101,109,101,109,101,109,101,109,104,114,116];
const points=[0,9,18,27,36,44,50,56,62,68,74,80,86,92,98,106,110,112];
for(let t=Date.parse("2026-07-06");t<=Date.parse("2026-12-17");t+=86400000){
  const date=new Date(t).toISOString().slice(0,10);
  if(portfolioDailyCalendar(date).state!=="scheduled")continue;
  const i=bars.length,k=points.findIndex(x=>x>=i);
  const close=!k?80:Math.round(100*(prices[k-1]+(prices[k]-prices[k-1])*(i-points[k-1])/(points[k]-points[k-1])))/100;
  bars.push({date,open:close,high:close+1,low:close-1,close,volume:i===110?3500000:1000000+i*1000});
}
function triangle(rows){
  const d=scan(rows).detections.find(d=>d.family==="triangle");
  assert.ok(d);
  return d;
}
const first=rows=>rows[triangle(rows).trigger.confirmedI]?.date;
test("110 breakout stays on Dec 14 across daily cutoffs",()=>{
  assert.equal(triangle(bars.slice(0,109)).trigger.confirmedI,null);
  for(let n=110;n<=113;n++){
    const rows=bars.slice(0,n),d=triangle(rows);
    assert.deepEqual(d.anchors.map(a=>a.i),[86,98,92,106]);
    assert.equal(d.trigger.price,110);
    assert.equal(rows[d.trigger.confirmedI].date,"2026-12-14");
  }
});
test("mirrored descending triangle retains the first close below 110",()=>{
  const down=bars.map(b=>({...b,open:220-b.open,high:220-b.low,low:220-b.high,close:220-b.close}));
  assert.equal(triangle(down).trigger.type,"close_below");
  assert.equal(triangle(down.slice(0,109)).trigger.confirmedI,null);
  for(let n=110;n<=113;n++)assert.equal(first(down.slice(0,n)),"2026-12-14");
});
test("sliding history preserves the trading date",()=>{
  assert.equal(first(bars.slice(3)),"2026-12-14");
});
test("equal close and one marginal close do not confirm; the second does",()=>{
  const rows=bars.map((b,i)=>i<109?b:{...b,open:110,high:110.2+(i-109)*0.2,low:109,close:i===109?110:110.1});
  assert.equal(triangle(rows.slice(0,110)).trigger.confirmedI,null);
  assert.equal(triangle(rows.slice(0,111)).trigger.confirmedI,null);
  assert.equal(first(rows.slice(0,112)),"2026-12-16");
  assert.equal(first(rows),"2026-12-16");
});
test("a second structure with new anchor dates cannot inherit the old breakout",()=>{
  const later=bars.map(b=>({...b,date:b.date.replace("2026","2027")}));
  const rows=bars.concat(later);
  assert.ok(triangle(rows).anchors.every(a=>a.i>=bars.length));
  assert.equal(first(rows),"2027-12-14");
});

const replay=bars.concat([112.67,109.33,106,103.33,100.67,98,96].map((close,k)=>({
  date:"2026-12-"+[18,21,22,23,24,28,29][k],open:close,high:close+1,low:close-1,
  close,volume:1000000+(113+k)*1000
})));
test("a breakout below the score floor cannot backdate a later qualified triangle",()=>{
  // Control detector scores only; exercise the real selection and tracking logic.
  const scored=new Function(section("function calcMA(","async function loadHistory(")+
    section("function pClamp(","function patternCurrentRange(")+`
    const detect=pDetectTriangle;
    pDetectTriangle=(ctx,kind)=>{
      const d=detect(ctx,kind);
      if(d?.state==="confirmed")d.score=ctx.bars.length<=110?71:78;
      return d;
    };
    return pScanPatterns;`)();
  const before=scored(replay.slice(0,110));
  assert.equal(before.triangleRecords.length,0);
  assert.ok(!before.detections.some(d=>d.family==="triangle"&&d.state==="confirmed"));
  for(let n=111;n<=replay.length;n++){
    const result=scored(replay.slice(0,n));
    const record=result.triangleRecords.find(d=>d.anchors.map(a=>a.i).join()==="86,98,92,106");
    assert.equal(record.trigger.confirmedI,110);
    assert.equal(record.score,78);
    assert.equal(record.failedI,n<118?null:117);
    if(n===111)assert.equal(result.detections.find(d=>d.family==="triangle").trigger.confirmedI,110);
  }
});
function original(rows){
  const result=scan(rows);
  const matches=result.triangleRecords.filter(d=>d.anchors.map(a=>a.date).join()===
    [86,98,92,106].map(i=>bars[i].date).join());
  assert.equal(matches.length,1);
  return matches[0];
}
test("daily cutoffs keep the last confirmed boundary, not the trigger or a future line",()=>{
  assert.equal(scan(replay.slice(0,109)).triangleRecords.length,0);
  for(let n=110;n<=120;n++){
    const rows=replay.slice(0,n),d=original(rows);
    assert.equal(rows[d.trigger.confirmedI].date,"2026-12-14");
    assert.equal(d.trigger.price,110);
    assert.equal(d.lastSeenI,Math.min(n-1,112));
    assert.equal(d.invalidation.price.toFixed(2),["102.93","103.05","103.17","103.28"][Math.min(n-110,3)]);
    assert.equal(d.state,n<118?"confirmed":"failed");
    assert.equal(d.failedI,n<118?null:117);
    if(n>=118)assert.equal(rows[d.failedI].date,"2026-12-24");
  }
});
test("equal close and wick do not fail; a later recovery cannot erase a strict break",()=>{
  const rows=replay.slice(0,114);
  const price=original(rows).invalidation.price;
  const next=(date,close)=>({date,open:close,high:close+1,low:close-1,close,volume:1000000});
  rows.push(next("2026-12-21",price));
  assert.equal(original(rows).failedI,null);
  rows.push(next("2026-12-22",price-0.01),next("2026-12-23",112));
  assert.equal(original(rows).failedI,115);
});
test("mirrored breakdown fails only on a close above the frozen upper line",()=>{
  const rows=replay.map(b=>({...b,open:220-b.open,high:220-b.low,low:220-b.high,close:220-b.close}));
  const d=scan(rows).triangleRecords.find(d=>d.trigger.confirmedI===109);
  assert.equal(d.invalidation.type,"close_above");
  assert.equal(d.invalidation.price.toFixed(2),"116.72");
  assert.equal(d.failedI,117);
});
test("shifting the left edge keeps dates; a new four-anchor structure is separate",()=>{
  const shifted=replay.slice(3),d=original(shifted);
  assert.equal(shifted[d.trigger.confirmedI].date,"2026-12-14");
  assert.equal(shifted[d.failedI].date,"2026-12-24");
  const twice=replay.concat(bars.map(b=>({...b,date:b.date.replace("2026","2027")})));
  const records=scan(twice).triangleRecords;
  assert.equal(records.filter(r=>r.trigger.confirmedI===109).length,1);
  assert.equal(records.find(r=>r.trigger.confirmedI===109).failedI,117);
  assert.equal(records.find(r=>r.trigger.confirmedI===229).failedI,null);
});
