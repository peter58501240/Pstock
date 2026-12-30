const test=require("node:test");
const assert=require("node:assert/strict");
const {portfolioDailyCalendar}=require("../trade-calendar.js");
const html=require("node:fs").readFileSync(require("node:path").join(__dirname,"..","index.html"),"utf8");
const section=(a,b)=>html.slice(html.indexOf(a),html.indexOf(b,html.indexOf(a)));
const source=section("function calcMA(","async function loadHistory(")+
  section("function pClamp(","function patternCurrentRange(");
const {scan,key}=new Function(source+";return {scan:pScanPatterns,key:pStructureKey};")();
const dates=[];
for(let t=Date.parse("2026-07-06");t<=Date.parse("2026-11-20");t+=86400000){
  const day=new Date(t).toISOString().slice(0,10);
  if(portfolioDailyCalendar(day).state==="scheduled")dates.push(day);
}
function fixture(shoulders,inverse,sloped=false){
  const points=shoulders?[[0,60],[40,110],[48,sloped?97:95],[56,125],[64,95]]:
    [[0,60],[40,110],[56,95]];
  points.push([72,110],[80,90],[82,86],[88,104],[91,114],[93,88]);
  return dates.map((date,i)=>{
    const j=points.findIndex(([k])=>k>=i),[k,y]=points[j],[h,z]=points[j-1]||[-1,0];
    const p=z+(y-z)*(i-h)/(k-h),close=inverse?200-p:p;
    return {date,open:close,close,high:close+1,low:close-1,volume:i>=79&&i<=82?4000000:1000000};
  });
}
test("each neck pivot distinguishes structures; shifting bar indices does not",()=>{
  const bars=fixture(true,false);
  const original=scan(bars.slice(0,84)).reversalRecords.find(d=>d.name==="頭肩頂");
  const shifted=scan(bars.slice(3,84)).reversalRecords.find(d=>d.name==="頭肩頂");
  assert.equal(key(original),key(shifted));
  for(const n of [0,1]){
    const neckAnchors=original.neckAnchors.map((a,j)=>j===n?{...a,i:a.i+1,date:dates[a.i+1]}:a);
    assert.notEqual(key(original),key({...original,neckAnchors}));
  }
});
for(const shoulders of [false,true])for(const inverse of [false,true]){
  const name=shoulders?(inverse?"頭肩底":"頭肩頂"):(inverse?"雙底":"雙頂");
  const bars=fixture(shoulders,inverse);
  test(name+": daily cutoffs, competing candidates and irreversible close failure",()=>{
    for(let i=78;i<bars.length;i++){
      const rows=bars.slice(0,i+1),result=scan(rows);
      const matches=result.reversalRecords.filter(r=>r.name===name);
      assert.equal(matches.length,i<79?0:1,rows[i].date);
      if(i<79)continue;
      const r=matches[0],candidate=result.detections.find(d=>d.name===name);
      assert.equal(rows[r.trigger.confirmedI].date,"2026-11-02");
      assert.equal(r.trigger.price,inverse?106:94);
      assert.equal(r.invalidation.price,inverse?89:111);
      assert.equal(r.state,i<91?"confirmed":"failed");
      assert.equal(r.failedI,i<91?null:91);
      if(i>=91)assert.equal(rows[r.failedI].date,"2026-11-18");
      if(i<=83)assert.equal(candidate.trigger.confirmedI,79);
      if(shoulders){
        assert.deepEqual(r.neckAnchors.map(a=>a.i),[48,64]);
        if(i===83)assert.equal(result.primary.name,inverse?"尖底反轉":"尖頂反轉");
        if(i===88||i===91)assert.equal(candidate.state,r.state);
      }else if(i===88)assert.equal(candidate,undefined);
    }
  });
  test(name+": wick or equal close is not failure; left trim preserves dated identity",()=>{
    const rows=bars.slice(3,91);
    const limit=inverse?89:111;
    rows.push({...bars[91],open:limit,high:limit+2,low:limit-2,close:limit});
    const record=scan(rows,"confirmed").reversalRecords.find(d=>d.name===name);
    assert.equal(rows[record.trigger.confirmedI].date,"2026-11-02");
    assert.equal(record.failedI,null);
  });
  if(shoulders)test(name+": sloping neck uses the line at each cutoff, not the final line price",()=>{
    const slope=fixture(true,inverse,true);
    for(let i=79;i<=85;i++){
      const result=scan(slope.slice(0,i+1));
      const d=result.detections.find(d=>d.name===name);
      const neck=96-(i-48)*2/16;
      assert.equal(d.trigger.price,inverse?200-neck:neck);
      assert.equal(d.trigger.confirmedI,i===79?null:80);
      const r=result.reversalRecords.find(r=>r.name===name);
      if(i===79)assert.equal(r,undefined);
      else{
        assert.equal(r.trigger.price,inverse?108:92);
        assert.equal(slope[r.trigger.confirmedI].date,"2026-11-03");
      }
    }
  });
}
