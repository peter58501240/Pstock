"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const V=require("../validation-core.js");
// Actual sessions, including the Christmas closure and intervening weekends.
const days=[1,2,3,4,7,8,9,10,11,14,15,16,17,18,21,22,23,24,28,29,30]
  .map(d=>"2026-12-"+String(d).padStart(2,"0"));
function fixture(extra={},prices={},latest=days[20]){
  const row={code:"1234",name:"測試",close:100,score:90,stage:"confirmed",
    plans:[{stage:"confirmed",opening:[98,105],stop:92}],...extra};
  const lists={candidates:["1234"],signals:["1234"],nearby:[],swing:[],lab:[]};
  const snap={day:days[0],rows:{"1234":row},lists};
  const bars=Array.from({length:20},()=>[100,105,95,101]);
  return V.collect(snap,{dates:days.slice(1),bars:{"1234":bars},...prices},latest,days)[0];
}
const stats=(r,n=1)=>V.stats([r],n,new Map());
test("30/60 sessions preserve shorter results over year-end and holidays",()=>{
  const cal=require("../trade-calendar.js"), dates=days.slice(1);
  for(let t=Date.parse("2026-12-31");dates.length<60;t+=86400000){
    const d=new Date(t).toISOString().slice(0,10);
    if(cal.portfolioDailyCalendar(d).state==="scheduled")dates.push(d);
  }
  assert.deepEqual(V.horizons,[1,5,10,15,20,30,60]);
  const bars=dates.map(()=>[100,112,90,110]);
  const row=(ds,b=bars)=>fixture({},{dates:ds,bars:{1234:b}},ds.at(-1));
  for(const n of [20,21,29,30,59,60]){
    const r=row(dates.slice(0,n));
    for(const h of V.horizons)assert.equal(stats(r,h)[h<=n?"count":"pending"],1);
  }
  const bench=new Map([days[0],...dates].map(d=>[d,100]));
  assert.ok(Math.abs(V.stats([row(dates)],60,bench).excess-10)<1e-8);
  bench.delete(dates[30]);
  assert.equal(V.stats([row(dates)],60,bench).excess,null);
  for(const r of [row(dates,bars.map((v,i)=>i===30?null:v)),
                  row(dates.filter((_,i)=>i!==30)),row(dates.toSpliced(30,0,dates[30]))]){
    assert.equal(stats(r,30).count,1);
    assert.equal(stats(r,60).missing,1);
  }
});
function single(day,end,close=110,known=[day,end],cache=null){
  const snap={day,rows:{A:{close:100,plans:[{stage:"confirmed",opening:[98,105]}]}},
    lists:{signals:["A"],candidates:["A"],nearby:[],swing:[],lab:[]}};
  return V.collect(snap,{dates:[end],bars:{A:[[100,115,85,close]]}},end,known,V.benchmark(cache))[0];
}
test("July 13 is D+1 after July 9; missing either traded session still blocks",()=>{
  const a="2026-07-09",b="2026-07-13";
  assert.equal(stats(single(a,b)).count,1);
  assert.equal(stats(single("2026-07-08",b)).missing,1);
  assert.equal(stats(single(a,"2026-07-14")).missing,1);
  assert.equal(stats(single(a,"2026-07-10")).missing,1);
});
test("a missing recommendation AND a missing quote cannot move D+2 into D+1",()=>{
  const [a,b,c]=days.slice(15,18);
  const cache={basis:"official_unadjusted_close",days:{[b]:{"0050":{market_date:b,close:108,source:"TWSE MI_INDEX JSON"}}}};
  for(const evidence of [null,cache]){
    const x=single(a,c,110,[a,c],evidence);
    assert.equal(x.opening,"開盤缺資料");
    assert.equal(stats(x).missing,1);
    assert.equal(stats(x).avg,null);
  }
  assert.equal(stats(single(a,b)).count,1);
  assert.equal(stats(single(c,days[18])).count,1);
  assert.equal(stats(single("2026-10-22","2026-10-27")).count,1);
  assert.equal(stats(single(c,"2026-12-25")).count,0);
  assert.equal(stats(single("2027-12-31","2028-01-03")).count,0);
});
test("only a matching official close can flag a calendar conflict; no missing ETF is filled",()=>{
  const holiday="2026-12-25",a="2026-12-24",b="2026-12-28";
  const row={market_date:holiday,source:"TWSE",close:100};
  const cache={basis:"official_unadjusted_close",days:{[holiday]:{"0050":row}}};
  // Synthetic disagreement with the schedule: never silently choose one source.
  assert.equal(stats(single(a,b,110,[a,b],cache)).missing,1);
  row.market_date=a;
  assert.equal(stats(single(a,b,110,[a,b],cache)).count,1);
  assert.equal(V.benchmark(cache).size,0);
});
test("paired stock, ETF and excess share one sample without dropping the full-cohort mean",()=>{
  const [a,b,c]=days.slice(15,18);
  const rows=[single(a,b),single(b,c,90)];
  const result=V.stats(rows,1,new Map([[a,100],[b,102]]));
  assert.equal(result.count,2);
  assert.equal(result.paired,1);
  assert.ok(Math.abs(result.avg)<1e-8);
  assert.ok(Math.abs(result.pairedAvg-10)<1e-8);
  assert.ok(Math.abs(result.pairedAvg-result.ref-result.excess)<1e-8);
  assert.equal(V.stats(rows,1,new Map()).pairedAvg,null);
});
test("a later calendar gap cannot erase the opening or an already completed horizon",()=>{
  const broken=fixture({},{dates:[...days.slice(1,6),...days.slice(7)]});
  assert.equal(broken.opening,"開盤在區間內");
  assert.equal(stats(broken,1).avg,stats(fixture(),1).avg);
  assert.equal(stats(broken,5).count,1);
  assert.equal(stats(broken,10).missing,1);
  assert.equal(stats(broken,20).missing,1);
  const future=fixture({},{dates:days.slice(1)},days[5]);
  assert.equal(stats(future,5).count,1);
  assert.equal(stats(future,10).count,0);
});
test("pending, stale, duplicate, missing and invalid candles are never zero returns",()=>{
  const empty=fixture({},{dates:[],bars:{}},days[0]);
  assert.equal(stats(empty).pending,1);
  assert.equal(empty.opening,"待開盤");
  assert.equal(stats(empty).missing,0);
  assert.equal(stats(empty).win,null);
  assert.equal(stats(fixture({},{dates:[]})).missing,1);
  assert.equal(stats(fixture({},{dates:[days[2]]})).missing,1);
  assert.equal(stats(fixture({},{dates:[days[1],days[1]]})).missing,1);
  const x=fixture();
  x.bars[1]=null;
  assert.equal(stats(x,5).missing,1);
  assert.equal(stats(x,1).count,1);
  x.bars[0]=[100,102,98,106];
  assert.equal(stats(x).avg,null);
});
test("first published confirmed plan only; review does not become executable",()=>{
  const r=fixture({plans:[{stage:"wait"},{stage:"confirmed",opening:[90,99]},
    {stage:"confirmed",opening:[99,101]}]});
  assert.equal(r.opening,"開盤高於上限");
  assert.equal(fixture({open_review:true}).opening,"開盤區間待核");
  assert.equal(fixture().opening,"開盤在區間內");
  assert.equal(fixture({plans:[{stage:"confirmed",opening:[100,100]}]}).opening,"開盤在區間內");
});
test("trigger day high is not a rebound after failure; ignore future prices",()=>{
  const r=fixture();
  r.bars[0]=[100,115,91,100];
  r.bars[1]=[100,121,95,120];
  assert.equal(stats(r).rebounds,0);
  assert.equal(stats(r).stopped,1);
  assert.equal(stats(r).win,0);
  assert.equal(stats(r).hit(15),100);
  assert.equal(stats(r).hit(20),0);
  assert.equal(stats(r,5).rebounds,1);
  assert.equal(stats(r,20).hit(20),100);
});
test("opening returns exclude overnight gap; benchmark requires paired official closes",()=>{
  const x=fixture();
  x.bars[0]=[110,111,99,110]; x.open=110;
  const paired=new Map([[days[0],100],[days[1],105]]);
  const a=V.stats([x],1,paired);
  assert.equal(a.openAvg,0);
  assert.ok(Math.abs(a.excess-5)<1e-8);
  assert.equal(V.stats([x],5,paired).excess,null);
  assert.equal(V.benchmark({days:{}}).size,0);
});
test("dedup before looking at outcomes and independent strategy groups",()=>{
  const r=fixture({},{bars:{}});
  const next={...fixture(),day:days[1],swing:{setup:"回踩"},lab:{setup:"回踩"}};
  const a=V.stats([next,r],1,new Map(),true);
  assert.equal(a.repeats,1);
  assert.equal(a.count,0);
  assert.deepEqual(V.groups([next],"strategy").map(g=>g.rows.length),[1,1,1,1]);
  assert.deepEqual(V.groups([next],"score").map(g=>g.rows.length),[1,0,0,0]);
});
