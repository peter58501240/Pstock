const test=require("node:test");
const assert=require("node:assert/strict");
const {portfolioDailyCalendar}=require("../trade-calendar.js");
const html=require("node:fs").readFileSync(require("node:path").join(__dirname,"..","index.html"),"utf8");
const section=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
const {scan,trend,overlay}=new Function(
  section("function calcMA(","async function loadHistory(")+
  section("function pClamp(","function patternCurrentRange(")+
  section("function buildTrendPatternOverlay(","function updateTrendPatternSummary(")+
  ";return {scan:pScanPatterns,trend:buildTrendPatternOverlay,overlay:pOverlay};"
)();
const dates=[];
for(let t=Date.parse("2026-07-06");t<=Date.parse("2026-11-20");t+=86400000){
  const day=new Date(t).toISOString().slice(0,10);
  if(portfolioDailyCalendar(day).state==="scheduled")dates.push(day);
}
function fixture(qm,bull){
  const points=[[0,60],[40,110],[48,qm?97:95],[56,qm?125:110],[64,95],[72,110],
    [80,90],[82,86],[88,104],[91,qm?129:114],[93,90]];
  return dates.map((date,i)=>{
    const j=points.findIndex(([k])=>k>=i),[k,y]=points[j],[h,z]=points[j-1]||[-1,0];
    const p=z+(y-z)*(i-h)/(k-h),close=bull?200-p:p;
    return {date,open:close,close,high:close+1,low:close-1,volume:i>=79&&i<=82?4000000:1000000};
  });
}
for(const qm of [true,false])for(const bull of [false,true]){
  const bars=fixture(qm,bull),family=qm?"quasimodo":"triple";
  const name=family+(bull?" bullish":" bearish");
  const first=qm?74:79,confirmed=qm?"2026-10-22":"2026-11-02";
  const limit=qm?(bull?74:126):(bull?89:111);
  const matches=d=>d.family===family&&d.bias===(bull?"bullish":"bearish");
  test(name+": causal daily cutoffs, unchanged competition and first invalidating close",()=>{
    for(let i=72;i<bars.length;i++){
      const rows=bars.slice(0,i+1),result=scan(rows);
      const d=result.detections.find(matches);
      const records=result.reversalRecords.filter(matches);
      assert.equal(records.length,i<first?0:1,rows[i].date);
      if(i<first){
        assert.equal(d?.trigger.confirmedI??null,null);
        continue;
      }
      const r=records[0];
      assert.equal(rows[r.trigger.confirmedI].date,confirmed);
      assert.deepEqual(r.anchors.map(p=>p.i),qm?[40,56,64,72]:[40,56,72]);
      assert.equal(r.trigger.price,qm?(bull?89:111):(bull?106:94));
      assert.equal(r.invalidation.price,limit);
      assert.equal(r.state,i<91?"confirmed":"failed");
      assert.equal(r.failedI,i<91?null:91);
      if(i>=91)assert.equal(rows[r.failedI].date,"2026-11-18");
      if(i<=91){
        assert.equal(d.trigger.confirmedI,first);
        assert.equal(d.state,r.state);
        assert.equal(d.failedI,r.failedI);
      }
      if(i===first){
        assert.equal(d.score,qm?91:92);
        assert.equal(d.relevanceI,qm?72:79);
        const view=overlay(d,rows);
        assert.equal(view.annotations[0].x,confirmed);
        if(qm)assert.equal(trend(rows,result).annotations[0].x,confirmed);
      }
      if(i===83){
        if(qm)assert.equal(result.ambiguous,true);
        else assert.equal(result.primary.name,bull?"尖底反轉":"尖頂反轉");
      }
      if(i===91){
        assert.equal(result.primary,d);
        assert.equal(d.score,qm?93:72);
        assert.deepEqual(trend(rows,result).levels,[]);
        assert.deepEqual(overlay(d,rows).annotations,[]);
      }
    }
  });
  test(name+": equal close and wick preserve the structure across a shifted window",()=>{
    const rows=bars.slice(3,91);
    rows.push({...bars[91],open:limit,high:limit+2,low:limit-2,close:limit});
    const result=scan(rows,"confirmed");
    const record=result.reversalRecords.find(matches);
    assert.equal(rows[record.trigger.confirmedI].date,confirmed);
    assert.equal(record.failedI,null);
    assert.equal(record.state,"confirmed");
  });
}
