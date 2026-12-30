const test=require("node:test");
const assert=require("node:assert/strict");
const {portfolioDailyCalendar}=require("../trade-calendar.js");
const html=require("node:fs").readFileSync(require("node:path").join(__dirname,"..","index.html"),"utf8");
const {autoTrendLines,horizontalSide,distinctHorizontalLevels,trendChartShapes}=new Function(
  html.slice(html.indexOf("function calcMA("),html.indexOf("async function loadHistory("))+
  ";return {autoTrendLines,horizontalSide,distinctHorizontalLevels,trendChartShapes};"
)();

const dates=[];
for(let t=Date.parse("2026-07-06");t<=Date.parse("2026-12-29");t+=86400000){
  const day=new Date(t).toISOString().slice(0,10);
  if(portfolioDailyCalendar(day).state==="scheduled") dates.push(day);
}
function levels(idx,a){
  assert.equal(dates.length,120);
  const bars=dates.map((date,i)=>{
    const k=idx.findIndex(x=>x>=i);
    const close=!k?a[0]:Math.round(100*(a[k-1]+(a[k]-a[k-1])*(i-idx[k-1])/(idx[k]-idx[k-1])))/100;
    return {date,open:close,high:close+1,low:close-1,close,volume:i===110?3500000:1000000+i*1000};
  });
  return autoTrendLines(bars).lines.filter(l=>l.kind==="support"||l.kind==="resistance").map(l=>[l.kind,l.y0]);
}

test("A: exact horizontal overlay draws once, not when dates or slopes differ",()=>{
  const p={type:"line",x0:"2026-12-17",x1:"2026-12-29",y0:140,y1:140,color:"blue"};
  const s={...p,color:"gray"},longer={...s,x0:"2026-12-16"},slope={...s,y1:141};
  assert.deepEqual(trendChartShapes([p],[s,longer,slope]),[p,longer,slope]);
  assert.deepEqual(trendChartShapes([],[s]),[s]);
  assert.deepEqual(trendChartShapes([p],[]),[p]);
});
test("B: 106 is not also resistance after the rebound to 110",()=>{
  assert.deepEqual(levels([0,8,16,24,32,40,48,56,64,72,80,88,96,104,112,119],
    [160,171,155,165,140,150,125,135,110,120,95,105,85,105,95,110]),
    [["support",109],["support",106]]);
});
test("C: 103 stays resistance after the failed breakout to 96",()=>{
  assert.deepEqual(levels([0,9,18,27,36,44,50,56,62,68,74,80,86,92,98,106,110,112,115,118,119],
    [80,89,84,95,90,101,109,101,109,101,109,101,109,101,109,104,114,116,106,98,96]),
    [["resistance",100],["resistance",103],["support",96],["support",90]]);
});
const side=closes=>horizontalSide(100,closes.map(close=>({close})),0.25);
test("crossing beyond tolerance overrides the previous side",()=>{
  assert.equal(side([99,99,99,99,100.26]),"S");
  assert.equal(side([101,101,101,101,99.74]),"R");
});
test("equal and boundary prices follow the last five closes",()=>{
  assert.equal(side([99,99,100,100,100]),"S");
  assert.equal(side([99,99,99,99,100.25]),"R");
  assert.equal(side([101,101,101,101,99.75]),"S");
});
const R=(level,score,emerging=false)=>({type:"R",level,score,emerging});
const S=(level,score)=>({type:"S",level,score});
test("mature support beats an overlapping reaction; deeper candidates fill the cap",()=>{
  const rs=[R(100.25,200,true),R(104,90),R(108,80),R(112,70)],ss=[S(100,120)];
  assert.deepEqual(distinctHorizontalLevels(rs,ss,0.25),{resistances:rs.slice(1,3),supports:ss});
});
test("same level keeps higher score; separate nearby levels remain visible",()=>{
  const r=R(100,130),s=S(99.74,90);
  assert.deepEqual(distinctHorizontalLevels([r],[S(100,110)],0.25),{resistances:[r],supports:[]});
  assert.deepEqual(distinctHorizontalLevels([r],[s],0.25),{resistances:[r],supports:[s]});
});
