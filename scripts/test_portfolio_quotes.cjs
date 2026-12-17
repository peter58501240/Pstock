// Offline: execute the shipped portfolio quote functions, without live requests.
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const {join}=require('node:path');
const html=readFileSync(join(__dirname,'..','index.html'),'utf8');
const code=html.slice(html.indexOf('function portfolioInSession('),html.indexOf('async function loadPortfolioHistory('));
const boot=new Function('pricePayload','liveOk','livePrices','taipeiNowParts','isTaiwanMarketHours',code+'return {portfolioDailyChange,portfolioQuote,portfolioDailyDisplay,portfolioDailyCalendar,portfolioDailyPreviousScheduled,portfolioDailyCalculate}');
const day='2026-12-16',prev='2026-12-15';
const pair=(close,market_date)=>({close,market_date,source:'official'});
const holdings=[{code:'00935',qty:550,fallback:41.8},{code:'3491',qty:10,fallback:1705}];
function setup(missing=false,live=false,session=false){
  const d={trade_date:day,previous_date:prev,basis:'official_unadjusted_close',prices:{'00935':pair(42.29,day),'3491':pair(1470,day)},previous_prices:{'00935':pair(40.92,prev),'3491':pair(1430,prev)},errors:[]};
  if(missing)d.previous_prices['00935']=pair(42.1,'2026-12-14');
  const meta={quoteAt:Date.parse(day+'T09:59:00+08:00'),dailyCodeOK:true};
  const f=boot({portfolio_daily:d,prices:{}},live,{'00935':{close:100,prev:90,...meta},'3491':{close:1600,prev:1500,...meta}},()=>({weekday:'Wed',hour:session?10:21,minute:0}),()=>session);
  return {f,d,rows:holdings.map(h=>({...h,...f.portfolioQuote(h)}))};
}
test('official closes beat undated live prices outside session',()=>{
  const {f,rows}=setup(false,true);const d=f.portfolioDailyChange(rows,null,day);
  assert.equal(d.amount,1154);assert.equal(d.covered,2);assert.equal(d.live,false);
  assert.equal(rows[0].close,42.29);
});
test('missing prior exact date suppresses incomplete aggregate, not two-day change',()=>{
  const {f,rows}=setup(true);const d=f.portfolioDailyChange(rows,null,day);
  assert.equal(d.amount,null);assert.equal(d.pct,null);assert.equal(d.covered,0);assert.equal(d.live,true);assert.match(d.officialMissing[0],/00935 缺2026-12-15 前收/);
  const formal=f.portfolioDailyCalculate(rows,day,false);assert.equal(formal.covered,1);assert.equal(formal.amount,null);
});
test('in session full live pair preserves live calculation',()=>{
  const {f,rows}=setup(false,true,true);const d=f.portfolioDailyChange(rows,null,day);
  assert.equal(d.live,true);assert.equal(d.amount,6500);
});
test('missing calendar prevents all calculations',()=>{
  const {f,d,rows}=setup();d.previous_date=null;const result=f.portfolioDailyChange(rows,null,day);
  assert.equal(result.amount,null);assert.equal(result.covered,0);
});

test('live missing timestamp must not use static fallback',()=>{
  const {d}=setup();const f=boot({portfolio_daily:d,prices:{}},true,{'00935':{close:100,prev:90,dailyCodeOK:true}},()=>({weekday:'Wed',hour:10,minute:0}),()=>true);
  const r=f.portfolioDailyChange(holdings,null,day);assert.equal(r.live,true);assert.equal(r.amount,null);assert.equal(r.covered,0);assert.match(r.missing.join(' '),/00935.*3491/);
});
test('formal 2330 close uses exact prior date and separate sources',()=>{
  const d={trade_date:day,previous_date:prev,basis:'official_unadjusted_close',prices:{'2330':{...pair(2020,day),source:'TWSE MI_INDEX JSON'}},previous_prices:{'2330':{...pair(2000,prev),source:'TWSE'}}};
  const f=boot({portfolio_daily:d,prices:{}},false,{},()=>({weekday:'Wed',hour:16,minute:0}),()=>false);
  const r=f.portfolioDailyChange([{code:'2330',qty:1}],null,day);const ui=f.portfolioDailyDisplay(r);assert.equal(r.amount,20);assert.equal(r.pct,1);assert.equal(ui.hint,"12/15 → 12/16｜官方收盤");assert.match(ui.details,/2026-12-16.*TWSE MI_INDEX JSON/);assert.match(ui.details,/2026-12-15.*TWSE/);
});

// V3: freeze quote times to the historical fixture, not actual market values.
test('published holiday calendar distinguishes scheduled closures from missing quotes',()=>{
  const {f}=setup();
  for(const date of ['2026-02-12','2026-10-23','2026-10-26','2026-12-25','2027-02-02','2027-12-24'])assert.equal(f.portfolioDailyCalendar(date).state,'closed');
  assert.equal(f.portfolioDailyCalendar(day).state,'scheduled');
  assert.equal(f.portfolioDailyCalendar('2028-01-03').state,'unknown');
  assert.equal(f.portfolioDailyPreviousScheduled('2026-12-25'),'2026-12-24');
  assert.equal(f.portfolioDailyPreviousScheduled('2026-10-26'),'2026-10-22');
  assert.equal(f.portfolioDailyPreviousScheduled('2027-01-01'),'2026-12-31');
});
test('weekday holiday uses complete prior formal pair both morning and afternoon',()=>{
  for(const hour of [10,16]){
    const {d}=setup();d.trade_date='2026-12-24';d.previous_date='2026-12-23';
    for(const q of Object.values(d.prices))q.market_date=d.trade_date;
    for(const q of Object.values(d.previous_prices))q.market_date=d.previous_date;
    const f=boot({portfolio_daily:d,prices:{}},false,{},()=>({weekday:'Fri',hour,minute:0}),()=>hour<13);
    const r=f.portfolioDailyChange(holdings,null,'2026-12-25');assert.equal(r.live,false);assert.equal(r.amount,1154);assert.match(f.portfolioDailyDisplay(r).details,/2026-12-25 休市/);
  }
});
test('holiday rejects older-than-latest scheduled snapshot',()=>{
  const {d}=setup();const f=boot({portfolio_daily:d,prices:{}},false,{},()=>({weekday:'Fri',hour:10,minute:0}),()=>true);
  const r=f.portfolioDailyChange(holdings,null,'2026-12-25');assert.equal(r.amount,null);assert.equal(r.trade,'2026-12-24');assert.match(r.calendarNote,/封存行情日期：2026-12-16/);
});
test('same-day partial close preserves full live estimate then switches when complete',()=>{
  const {d}=setup();const saved=d.prices['00935'];delete d.prices['00935'];
  const meta={quoteAt:Date.parse(day+'T09:59:00+08:00'),dailyCodeOK:true};
  const f=boot({portfolio_daily:d,prices:{}},true,{'00935':{close:100,prev:90,...meta},'3491':{close:1600,prev:1500,...meta}},()=>({weekday:'Wed',hour:16,minute:0}),()=>false);
  let r=f.portfolioDailyChange(holdings,null,day);assert.equal(r.live,true);assert.equal(r.amount,6500);assert.match(r.officialMissing[0],/00935 缺2026-12-16 本期收盤/);
  d.prices['00935']=saved;r=f.portfolioDailyChange(holdings,null,day);assert.equal(r.live,false);assert.equal(r.amount,1154);
});

test('complete live card stays concise even when formal data missing',()=>{
  const {d}=setup();delete d.previous_prices['00935'];
  const meta={quoteAt:Date.parse(day+'T13:30:00+08:00'),dailyCodeOK:true};
  const f=boot({portfolio_daily:d,prices:{}},true,{'00935':{close:100,prev:90,...meta},'3491':{close:1600,prev:1500,...meta}},()=>({weekday:'Wed',hour:21,minute:0}),()=>false);
  const ui=f.portfolioDailyDisplay(f.portfolioDailyChange(holdings,null,day));
  assert.equal(ui.label,'當日變動');assert.equal(ui.hint,'12/16 13:30｜鉅亨網');assert.equal(ui.amount,6500);assert.doesNotMatch(ui.hint,/缺|暫估/);
});

test('home and inventory refresh share both quote requests and report outcomes', async()=>{await (async(html,assert)=>{
  const source=html.slice(html.indexOf('let quoteRefreshPending=null;'),html.indexOf('renderRealized();\n$("homeRefreshBtn").onclick='));
  const makeButton=id=>({id,disabled:false,textContent:"",attrs:{},setAttribute(k,v){this.attrs[k]=v},removeAttribute(k){delete this.attrs[k]}});
  const home=makeButton('homeRefreshBtn'), inventory=makeButton('refreshBtn'),status={textContent:""};
  const nodes={homeRefreshBtn:home,refreshBtn:inventory,quoteRefreshStatus:status};
  const build=new Function('$', 'let lastQuoteRefreshAt=null,holdings=[{code:"00935"}],portfolioHistory=null,mode="complete",calls=[0,0];let gate=null;'+
    'function portfolioDay(){return "2026-12-17"} function portfolioDailyChange(){return {total:1,covered:mode==="complete"?1:0,amount:mode==="complete"?100:null}} '+
    'async function loadClosingFallback(){calls[0]++;if(gate)await gate;if(mode!=="fail")lastQuoteRefreshAt=new Date()} '+
    'async function loadRealtime(){calls[1]++;if(gate)await gate;} '+source+
    'return {refreshPortfolioQuotes,calls,setMode(v){mode=v},setGate(v){gate=v}};');
  const f=build(id=>nodes[id]);
  let release;f.setGate(new Promise(resolve=>{release=resolve}));
  const a=f.refreshPortfolioQuotes(),b=f.refreshPortfolioQuotes();assert.equal(a,b);
  assert.equal(home.disabled,true);assert.equal(inventory.disabled,true);assert.equal(home.textContent,"更新中…");
  await Promise.resolve();assert.deepEqual(f.calls,[1,1]);release();await a;
  assert.equal(status.textContent,"");assert.equal(home.disabled,false);assert.equal(home.textContent,"↻ 更新股價");assert.equal(inventory.textContent,"更新股價");
  f.setGate(null);f.setMode("partial");await f.refreshPortfolioQuotes();assert.equal(status.textContent,"行情未齊");
  f.setMode("fail");await f.refreshPortfolioQuotes();assert.equal(status.textContent,"更新失敗");assert.deepEqual(f.calls,[3,3]);
})(html,assert);});
