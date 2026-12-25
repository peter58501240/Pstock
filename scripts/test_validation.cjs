"use strict";
const {test}=require("node:test");
const assert=require("node:assert/strict");
const V=require("../validation-core.js");
const days=Array.from({length:21},(_,i)=>"2026-12-"+String(i+1).padStart(2,"0"));
function fixture(extra={},prices={},latest=days[20]){
  const row={code:"1234",name:"測試",close:100,score:90,stage:"confirmed",
    plans:[{stage:"confirmed",opening:[98,105],stop:92}],...extra};
  const lists={candidates:["1234"],signals:["1234"],nearby:[],swing:[],lab:[]};
  const snap={day:days[0],rows:{"1234":row},lists};
  const bars=Array.from({length:20},()=>[100,105,95,101]);
  return V.collect(snap,{dates:days.slice(1),bars:{"1234":bars},...prices},latest,days)[0];
}
const stats=(r,n=1)=>V.stats([r],n,new Map());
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
