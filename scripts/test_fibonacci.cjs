// Offline: node --test scripts/test_fibonacci.cjs
const {test}=require("node:test");
const assert=require("node:assert/strict");
const {readFileSync}=require("node:fs");
const {join}=require("node:path");
const html=readFileSync(join(__dirname,"..","index.html"),"utf8");
function part(from,to){
  const i=html.indexOf(from),j=html.indexOf(to,i);
  assert.ok(i>=0&&j>i,from);
  return html.slice(i,j);
}
// Run the shipped selectors, chart and price functions with no network or portfolio.
const boot=new Function("$","Plotly","localStorage","window","document","setTimeout","historyPayload",
  part("function dateMs(","function initialTrendRange(")+
  part("function calcMA(","// Ray-style automatic")+
  part("let fibInitialized=","function renderRealized(")+
  `return {fibValue, fibCurrentRatio, fibZoneText, ratios:FIB_RATIOS,resolveFibDrawing,
    sequence:b=>fibSwingSequence(b,calcATR(b,14)), buildFibCandidates,
    setFibAnchorEdit, applyFibAnchorFromDate, showFibTicker, renderFib, resetFibZoom, autoscaleFibY,
    selectedFibCandidate, stopFibAnchorEdit, visibleFibBars,
    setWaves:rows=>{fibCandidates=rows;populateFibWaves("0")}};`);
function setup(tickers={},saved={}){
  const el={},storage={value:JSON.stringify(saved),getItem(){return this.value},setItem(k,v){this.value=v}};
  const $=id=>el[id]??=( {value:"",classList:{toggle(){},remove(){}},dataset:{},on(){},addEventListener(){},
    get options(){return [...this.innerHTML.matchAll(/value="([^"]*)"/g)].map(m=>({value:m[1]}))}} );
  $("fibMode").value="projection";
  $("fibSnap").value="auto";
  function plot(c,traces,layout){Object.assign(c,{traces,layout});}
  const chart=$("fibChart");
  const Plotly={newPlot:plot,react:plot,purge(c){delete c.layout;delete c.traces;},
    relayout(c,changes){Object.assign(chart,changes);}};
  const f=boot($,Plotly,storage,{innerWidth:400},{addEventListener(){}},()=>{},{tickers});
  function show(code){$("fibTicker").value=code;f.showFibTicker(code);}
  function pick(which,date){f.setFibAnchorEdit(which);f.applyFibAnchorFromDate(date);}
  return {f,$,chart,show,pick,saved:()=>JSON.parse(storage.value)};
}

function synthetic(seed){
  let p=100;
  const rnd=()=> (seed=(Math.imul(seed,1664525)+1013904223)>>>0)/4294967296;
  return Array.from({length:100},(_,i)=>{
    const open=p,close=p*(1+.14*(rnd()-.5)),low=Math.min(p,close)*(1-.02*rnd()),high=Math.max(p,close)*(1+.02*rnd());
    p=close;
    return {date:new Date(Date.UTC(2026,0,i+1)).toISOString().slice(0,10),open,close,low,high,volume:5000};
  });
}

test("projection, retracement and extensions for both drawing directions",()=>{
  const {f}=setup();
  const expected=[
    [0,131,177],[.236,141.856,166.144],[.382,148.572,159.428],
    [.5,154,154],[.618,159.428,148.572],[.786,167.156,140.844],
    [.886,171.756,136.244],[1,177,131],[1.13,182.98,182.98],
    [1.272,189.512,189.512],[1.414,196.044,196.044],[1.618,205.428,205.428],[2,223,223]
  ];
  assert.deepEqual(f.ratios.map(x=>x.r),expected.map(x=>x[0]));
  for(const [r,p,d] of expected){
    for(const [start,end,project,retrace] of [[131,177,p,d],[177,131,308-p,308-d]]){
      const wave={start,end};
      assert.ok(Math.abs(f.fibValue(wave,r,"projection")-project)<1e-8);
      assert.ok(Math.abs(f.fibValue(wave,r,"retracement")-retrace)<1e-8);
      assert.ok(Math.abs(f.fibCurrentRatio(wave,project)-r)<1e-8);
      if(r>1) assert.equal(f.fibZoneText(wave,project,"retracement"),"延伸 "+r);
    }
  }
  assert.equal(f.fibZoneText({start:131,end:177},159.428,"retracement"),"回撤 38.2%");
  assert.equal(f.fibZoneText({start:177,end:131},125,"retracement"),"延伸 1.13 ～ 1.272");
  assert.match(f.fibZoneText({start:177,end:131},180,"retracement"),/起點 A/);
});
test("every confirmation follows its endpoint and major upgrades preserve chronology",()=>{
  const {f}=setup();
  let count=0;
  for(const seed of [781,20,12,24,43,92,183,855,991]){
    const bars=synthetic(seed),seq=f.sequence(bars);
    for(const [i,p] of seq.entries()){
      assert.ok(p.knownI>p.i);
      if(i) assert.ok(p.i>seq[i-1].i && p.type!==seq[i-1].type);
    }
    for(const c of f.buildFibCandidates(bars)){
      count++;
      assert.ok(c.p1.i<c.p2.i && c.p2.i<c.confirmPivot.i);
      assert.equal(c.direction==="up",c.start<c.end);
    }
  }
  assert.ok(count>0);
});
function candles(){
  const bars=synthetic(35).map(({date})=>({date,open:154,close:154,low:153,high:155,volume:100}));
  bars[12].high=177; bars[86].low=131;
  return bars;
}
test("manual drawing uses candle dates as the window rolls and refuses to guess",()=>{
  const {f}=setup(),bars=candles();
  const saved={date0:bars[86].date,date1:bars[12].date,y0:131,y1:177};
  const c=f.resolveFibDrawing(saved,bars.slice(3));
  assert.deepEqual([c.p1.i,c.p2.i,c.start,c.end],[83,9,131,177]);
  assert.equal(f.resolveFibDrawing(saved,bars.slice(13)),null);
  assert.equal(f.resolveFibDrawing({...saved,y1:131},bars),null);
  assert.equal(f.resolveFibDrawing({i0:10,i1:17,y0:153,y1:177},bars),null);
  assert.equal(f.resolveFibDrawing({i0:81,i1:7,y0:131,y1:177},bars).p1.date,saved.date0);
});

test("manual chart, reset and Y range use both selected anchors, including reverse time",async()=>{
  const bars=candles();
  const {f,show,$,chart,pick,saved}=setup({X:{name:"X",bars},Y:{name:"Y",bars:bars.slice(1,11)},Z:{bars:[]}});
  show("X");await Promise.resolve();
  f.setWaves([]);
  pick(0,bars[86].date);
  assert.deepEqual(saved(),{});
  f.applyFibAnchorFromDate(bars[12].date);
  assert.equal($("fibWave").value,"manual");
  assert.deepEqual(saved().X,{date0:bars[86].date,date1:bars[12].date,y0:131,y1:177});
  assert.ok(chart.layout.shapes.every(s=>s.x0===bars[12].date));
  assert.equal(chart.layout.xaxis.range[0],bars[2].date);
  assert.equal(f.visibleFibBars().length,98);
  assert.ok(chart.layout.annotations.some(x=>x.text==="0.382  148.57"));
  $("fibMode").value="retracement";f.renderFib();
  assert.ok(chart.layout.annotations.some(x=>x.text==="38.2%  159.43"));
  assert.ok(chart.layout.annotations.some(x=>x.text==="延伸 1.618  205.43"));
  assert.deepEqual(chart.traces.at(-1).text,["A (1)","B (0)"]);
  await f.autoscaleFibY();
  assert.ok(chart["yaxis.range"][1]>223);
  await f.resetFibZoom();
  assert.equal(chart["xaxis.range"][0],bars[2].date);
  pick(1,bars[86].date);
  assert.equal(saved().X.date1,bars[12].date);
  show("Y");await Promise.resolve();
  assert.equal(chart.layout.shapes.length,0);
  assert.deepEqual(chart.traces[0].x,bars.slice(1,11).map(b=>b.date));
  show("Z");assert.equal(chart.traces,undefined);
});
test("editing a secondary wave keeps its other anchor and cancel leaves storage untouched",async()=>{
  const bars=candles();
  const {f,$,show,pick,saved}=setup({X:{bars,name:"X"}},{X:{i0:86,i1:12,y0:131,y1:177}});
  show("X");await Promise.resolve();
  assert.equal(saved().X.date0,bars[86].date);
  function wave(i,j){
    return {p1:{i,date:bars[i].date,y:bars[i].low},p2:{i:j,date:bars[j].date,y:bars[j].high},
      start:bars[i].low,end:bars[j].high,direction:"up",waveCount:2};
  }
  f.setWaves([wave(3,12),wave(25,77)]);
  $("fibWave").value="1";
  f.setFibAnchorEdit(0);f.stopFibAnchorEdit();
  assert.equal(saved().X.date0,bars[86].date);
  pick(0,bars[6].date);
  assert.equal(saved().X.date1,bars[77].date);
  assert.equal(saved().X.y0,153);
  assert.equal(saved().X.y1,155);
  $("fibSnap").value="high";pick(0,bars[12].date);
  $("fibSnap").value="low";pick(1,bars[86].date);
  assert.equal(f.selectedFibCandidate().direction,"down");
  assert.equal(f.selectedFibCandidate().start,177);
  assert.equal(f.selectedFibCandidate().end,131);
});

test("a manual first high suggests the matching low and stale ambiguous drawings are retained",async()=>{
  const bars=candles().slice(0,10);
  const legacy={i0:3,i1:7,y0:153,y1:155};
  const {f,$,show,pick,saved}=setup({X:{name:"X",bars}},{X:legacy});
  show("X");await Promise.resolve();
  assert.match($("fibStatus").textContent,/舊錨點無法核對/);
  assert.deepEqual(saved().X,legacy);
  $("fibSnap").value="high";pick(0,bars[1].date);
  f.applyFibAnchorFromDate(bars[7].date);
  assert.equal(f.selectedFibCandidate().direction,"down");
  assert.deepEqual(saved().X,{date0:bars[1].date,date1:bars[7].date,y0:155,y1:153});
  assert.equal(f.resolveFibDrawing({i0:86,i1:22,y0:131,y1:177},candles()),null);
});
