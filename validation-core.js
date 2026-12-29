// Pure calculations shared by Pages and node:test. No rescoring and no API calls.
"use strict";
const Validation = (() => {
  const calendar = typeof module!=="undefined" ? require("./trade-calendar.js") :
    {portfolioDailyCalendar,portfolioDailyPreviousScheduled};
  const horizons = [1, 5, 10, 15, 20, 30, 60];
  const maxSessions = horizons.at(-1);
  const positive = n => Number.isFinite(n) && n > 0;
  const validDay = s => /^\d{4}-\d{2}-\d{2}$/.test(s) &&
    Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0,10) === s;
  const change = (a,b) => (b/a-1)*100;
  const validBar = b => Array.isArray(b) && b.length === 4 && b.every(positive)
    && b[2] <= Math.min(b[0],b[3]) && b[1] >= Math.max(b[0],b[3]);
  const mean = a => a.length ? a.reduce((s,v)=>s+v,0)/a.length : null;
  const rate = (a,fn) => a.length ? 100*a.filter(fn).length/a.length : null;
  const official = new Set(["TWSE","TWSE MI_INDEX JSON"]);
  function benchmark(cache) {
    const prices = new Map();
    if (cache?.basis !== "official_unadjusted_close") return prices;
    for (const [d,row] of Object.entries(cache.days || {})) {
      const x = row?.["0050"];
      if (validDay(d) && x?.market_date === d && official.has(x.source) && positive(x.close)) prices.set(d,x.close);
    }
    return prices;
  }
  // Never compress sessions. Separate pending labels from missing/stale archives.
  function outcome(item, n, bench) {
    const {day,close,dates,bars,open,plan,latest} = item;
    if (!positive(close)) return {status:"缺資料"};
    if (dates.length < n) {
      return {status: !item.calendarOK || (dates.at(-1) || day) < latest ? "缺資料" : "未到期"};
    }
    const path = Array.from({length:n},(_,i)=>bars[i]);
    if (!path.every(validBar)) return {status:"缺資料"};
    const end = dates[n-1], last = path[n-1][3];
    const pct = change(close,last);
    const max = Math.max(0,...path.map(b=>change(close,b[1])));
    const min = Math.min(0,...path.map(b=>change(close,b[2])));
    const ref = [day,...dates.slice(0,n)].every(d=>bench.has(d)) ? change(bench.get(day),bench.get(end)) : null;
    const stopDay = positive(plan?.stop) ? path.findIndex(b=>b[2]<=plan.stop) : -1;
    const rebound = stopDay >= 0 && path.slice(stopDay+1).some(b=>b[1]>=close*1.05-1e-8);
    return {status:"已到期",end,pct,max,min,ref,openPct:change(open,last),
      stop:stopDay<0 ? null : dates[stopDay],rebound};
  }
  const openingLabels = ["開盤在區間內","開盤高於上限","開盤低於下限","開盤區間待核","待開盤","開盤缺資料"];
  function openingState(item) {
    const range = item.plan?.opening;
    if (item.review || !Array.isArray(range) || range.length!==2 || !range.every(positive)
        || range[0]>range[1]) return openingLabels[3];
    if (!item.open) return item.day===item.latest ? openingLabels[4] : openingLabels[5];
    return openingLabels[item.open>range[1]?1:item.open<range[0]?2:0];
  }
  function sessions(day,record,latest,known,closes=new Map()) {
    // Keep the verified prefix. A gap on D+6 must not invalidate D+1 or D+5.
    // Never shift bars across a gap or choose between conflicting duplicate dates.
    const raw = record?.dates ?? [];
    const dates = [];
    // Official trading evidence can flag a conflict, but missing ETF data cannot erase a session.
    const evidence = [...known,...closes.keys()];
    if (Array.isArray(raw)) {
      for (const d of raw.slice(0,maxSessions)) {
        const prev = dates.at(-1) || day;
        if (!validDay(d) || d<=prev || d>latest || raw.indexOf(d)!==raw.lastIndexOf(d)
            || calendar.portfolioDailyCalendar(d).state!=="scheduled"
            || calendar.portfolioDailyPreviousScheduled(d)!==prev
            || evidence.some(k=>prev<k && k<d)) break;
        dates.push(d);
      }
    }
    const calendarOK = Array.isArray(raw) && raw.length===dates.length &&
      (dates.length===maxSessions || (dates.at(-1)||day)===latest);
    return {dates,calendarOK};
  }
  function collect(snap,record,latest,known,closes) {
    const {day,lists,rows} = snap;
    const {dates,calendarOK}=sessions(day,record,latest,known,closes);
    const members = Object.fromEntries(Object.entries(lists).map(([k,cs])=>[k,new Set(cs)]));
    const items = [];
    for(const [code,x] of Object.entries(rows)) {
      const rank = lists.candidates.indexOf(code)+1;
      const signal = members.signals.has(code), near = members.nearby.has(code);
      const plan = signal ? x.plans?.find(p=>p.stage==="confirmed") : null;
      const bars = record?.bars?.[code] || [];
      const open = dates.length && validBar(bars[0]) ? bars[0][0] : null;
      const item = {day,code,name:x.name,close:x.close,rank,displayRank:x.rank||rank,score:x.score,dates,bars,open,plan,
        latest,calendarOK,review:x.open_review,signal,near,stage:x.stage,partial:snap.status!=="ready",
        swing:members.swing.has(code)?x.swing:null,lab:members.lab.has(code)?x.lab:null};
      item.opening = signal ? openingState(item) : "";
      items.push(item);
    }
    return items;
  }

  function groups(items,tab) {
    const result=[];
    const add=(label,test)=>result.push({label,rows:items.filter(test)});
    if(tab==="rank"){
      for(const [a,b] of [[1,5],[6,10],[11,20],[21,50]]) add(a+"–"+b+" 名",x=>x.rank>=a&&x.rank<=b);
    } else if(tab==="score"){
      for(const [a,b,label] of [[90,Infinity,"90 分以上"],[80,90,"80 至未滿 90"],[70,80,"70 至未滿 80"],[-Infinity,70,"未滿 70 分"]])
        add(label,x=>x.rank && Number.isFinite(x.score) && x.score>=a && x.score<b);
    } else if(tab==="signals"){
      add("純觀察 · 前 50",x=>x.rank&&!x.signal&&!x.near&&x.stage==="wait");
      add("接近買點",x=>x.near);
      add("已出訊號",x=>x.signal);
      for(const label of openingLabels) add(label,x=>x.opening===label);
    } else if(tab==="strategy"){
      for(const [key,source] of [["swing","日線波段"],["lab","交易機會"]]){
        add(source+" · 全榜",x=>x[key]);
        const setups = new Set(items.map(x=>x[key]?.setup).filter(Boolean));
        for(const setup of [...setups].sort()) add(source+" ／ "+setup,x=>x[key]?.setup===setup);
      }
    } else if(tab==="risk"){
      add("開盤在區間內",x=>x.opening===openingLabels[0]);
      add("開盤高於上限",x=>x.opening===openingLabels[1]);
      add("開盤低於下限",x=>x.opening===openingLabels[2]);
      add("訊號有失敗線",x=>positive(x.plan?.stop));
    }
    return result;
  }

  function stats(rows,n,bench,unique=false) {
    const seen=new Set(), details=[];
    let repeats=0;
    // Identify repetitions within this cohort before looking at future returns.
    for(const item of [...rows].sort((a,b)=>a.day.localeCompare(b.day))){
      const repeat=seen.has(item.code);
      seen.add(item.code);
      if (repeat) repeats++;
      if (!repeat || !unique) details.push({...item,repeat,...outcome(item,n,bench)});
    }
    const valid=details.filter(r=>r.status==="已到期");
    const paired=valid.filter(r=>Number.isFinite(r.ref));
    const stopped=valid.filter(r=>r.stop);
    return {details,repeats,size:seen.size,total:details.length,count:valid.length,
      days:new Set(valid.map(r=>r.day)).size,
      pending:details.filter(r=>r.status==="未到期").length,
      missing:details.filter(r=>r.status==="缺資料").length,
      win:rate(valid,r=>r.pct>0),avg:mean(valid.map(r=>r.pct)),avgLow:mean(valid.map(r=>r.min)),
      worst:valid.length?Math.min(...valid.map(r=>r.min)):null,
      paired:paired.length,pairedAvg:mean(paired.map(r=>r.pct)),
      ref:mean(paired.map(r=>r.ref)),excess:mean(paired.map(r=>r.pct-r.ref)),
      openAvg:mean(valid.map(r=>r.openPct)),openWin:rate(valid,r=>r.openPct>0),
      bigUp:valid.filter(r=>r.openPct>=5-1e-8).length,bigDown:valid.filter(r=>r.openPct<=-5+1e-8).length,
      stopped:stopped.length,stopSample:valid.filter(r=>positive(r.plan?.stop)).length,
      rebounds:stopped.filter(r=>r.rebound).length,
      hit:threshold=>rate(valid,r=>r.max>=threshold-1e-8)};
  }
  return {benchmark,collect,groups,stats,horizons,validDay,validBar,sessions,openingLabels};
})();
if(typeof module!=="undefined") module.exports=Validation;
