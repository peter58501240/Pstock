// Offline: execute the shipped portfolio quote functions, without live requests.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const html=readFileSync(join(__dirname,'..','index.html'),'utf8');
const code=html.slice(html.indexOf('function portfolioInSession('),html.indexOf('async function loadPortfolioHistory('));
const boot=new Function('pricePayload','liveOk','livePrices','taipeiNowParts','isTaiwanMarketHours',code+'return {portfolioDailyChange,portfolioQuote}');
const day='2026-12-16',prev='2026-12-15';
const pair=(close,market_date)=>({close,market_date,source:'official'});
const holdings=[{code:'00935',qty:550,fallback:41.8},{code:'3491',qty:10,fallback:1705}];
function setup(missing=false,live=false,session=false){
  const d={trade_date:day,previous_date:prev,basis:'official_unadjusted_close',prices:{'00935':pair(42.29,day),'3491':pair(1470,day)},previous_prices:{'00935':pair(40.92,prev),'3491':pair(1430,prev)},errors:[]};
  if(missing)d.previous_prices['00935']=pair(42.1,'2026-12-14');
  const f=boot({portfolio_daily:d,prices:{}},live,{'00935':{close:100,prev:90},'3491':{close:1600,prev:1500}},()=>({hour:session?10:21,minute:0}),()=>session);
  return {f,d,rows:holdings.map(h=>({...h,...f.portfolioQuote(h)}))};
}
test('official closes beat undated live prices outside session',()=>{
  const {f,rows}=setup(false,true);const d=f.portfolioDailyChange(rows,null,day);
  assert.equal(d.amount,1154);assert.equal(d.covered,2);assert.equal(d.live,false);
  assert.equal(rows[0].close,42.29);
});
test('missing prior exact date gives explicitly partial amount, not two-day change',()=>{
  const {f,rows}=setup(true);const d=f.portfolioDailyChange(rows,null,day);
  assert.equal(d.amount,400);assert.equal(d.covered,1);assert.match(d.missing[0],/00935/);
});
test('in session full live pair preserves live calculation',()=>{
  const {f,rows}=setup(false,true,true);const d=f.portfolioDailyChange(rows,null,day);
  assert.equal(d.live,true);assert.equal(d.amount,6500);
});
test('missing calendar prevents all calculations',()=>{
  const {f,d,rows}=setup();d.previous_date=null;const result=f.portfolioDailyChange(rows,null,day);
  assert.equal(result.amount,null);assert.equal(result.covered,0);
});
