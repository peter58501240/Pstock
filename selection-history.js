"use strict";
const $=id=>document.getElementById(id);
const esc=v=>String(v??"—").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const num=v=>Number.isFinite(v)?Number(v.toFixed(3)).toLocaleString("en-US"):"—";
const grid=obj=>'<div class="grid">'+Object.entries(obj).map(([k,v])=>'<div><small>'+esc(k)+'</small><b>'+esc(typeof v==="number"?num(v):v)+'</b></div>').join("")+'</div>';
const detail=(t,h)=>"<details><summary>"+esc(t)+"</summary>"+h+"</details>";
const text=(...parts)=>'<p>'+parts.filter(Boolean).map(esc).join(" · ")+'</p>';
const tabs={candidates:"觀察榜",nearby:"接近買點",signals:"已出訊號",tracking:"跨日追蹤",swing:"日線波段",lab:"交易機會",all:"全部"};
let dates=[],snap,perf,mode="candidates",token=0,closes=new Map();

function performanceHtml(x,record){
 const days=record.dates, bars=days.map((_,i)=>{
   const b=record.bars?.[x.code]?.[i];
   return Validation.validBar(b)?b:null;
 });
 const delta=p=>Number.isFinite(p)&&x.close>0?(p/x.close-1)*100:null;
 const pct=p=>{const v=delta(p);return v==null?"缺資料":'<span class="'+(v>0?"up":v<0?"down":"")+'">'+(v>0?"+":"")+v.toFixed(2)+"%</span>"};
 const unavailable=record.calendarOK?"未到期":"缺資料";
 const label=n=>n>days.length?unavailable:bars.slice(0,n).every(Boolean)?pct(bars[n-1][3]):"缺資料";
 const full=record.calendarOK&&days.length&&bars.every(Boolean);
 const extent=fn=>!days.length?unavailable:!full?"缺資料":pct(fn===Math.max?Math.max(...bars.map(b=>b[1])):Math.min(...bars.map(b=>b[2])));
 const items=Validation.horizons.map(n=>[n+" 日",label(n)]).concat([["期間最高",extent(Math.max)],["期間最低",extent(Math.min)]]);
 let h='<div class="grid">'+items.map(([k,v])=>'<div><small>'+k+'</small><b>'+v+'</b></div>').join("")+'</div>';
 if(!days.length)return h;
 const check=(title,fn)=>{
   const i=bars.findIndex(b=>b&&fn(b));
   return title+"："+(i>=0?"曾觸及 "+days[i]:full?"未觸及":"資料不全");
 };
 for(const p of (x.plans||[])){
   h+=text(p.source,p.setup,Number.isFinite(p.trigger)&&check("高點達觸發價",b=>b[1]>=p.trigger),
     Number.isFinite(p.stop)&&check("低點達失敗線",b=>b[2]<=p.stop),
     p.opening?.length===2&&("次日開盤："+(!bars[0]?"缺資料":bars[0][0]>=p.opening[0]&&bars[0][0]<=p.opening[1]?"區間內":"區間外")));
 }
 return h+detail("每日價格路徑 · "+days.length+" 日",days.map((d,i)=>text(d,bars[i]?"開／高／低／收 "+bars[i].map(num).join(" ／ "):"缺資料")).join("")+
 '<small>觸價不代表量價確認或成交，日線無法判定同日先後。</small>');
}

function plan(p){
 return text(p.source,p.setup,p.label||p.state,p.origin&&"起始 "+p.origin,p.action,p.evidence)+
 grid({"支撐":p.support,"觸發參考":p.trigger,"失敗線":p.stop,"風控上限":p.ceiling??p.cap??p.execution_plan?.ceiling,
 "參考價":p.reference,"目標／壓力":p.target??p.resistance,"計畫盈虧比 R":p.rr,"收盤盈虧比 R":p.close_rr,
 "風險 ATR":p.risk_atr,"開盤區間":p.opening?.map(num).join(" – ")});
}
function card(code,i){
 const x=snap.rows[code],m=x.metrics||{},s=x[mode];
 const state={confirmed:"收盤確認",near:"接近買點",wait:"仍需等待"};
 const points=x.parts?grid({"趨勢":x.parts[0],"低點":x.parts[1],"相對強度":x.parts[2],"量價":x.parts[3],
 "扣分前":x.raw,"乖離扣分":x.heat,"扣分前排名":x.raw_rank,"觀察分":x.score}):"";
 const strategies=[x.swing,x.lab].map((a,j)=>!a?"":detail((j?"交易機會":"日線波段")+" · "+a.setup+" ／ "+num(a.score)+" 分",
   (Object.keys(a.points).length?grid(a.points):"<small>原報表僅有總分</small>")+plan(a))).join("");
 return '<article><div class="line"><small>'+esc(s?"分榜 #"+(i+1):x.rank?"觀察 #"+x.rank:"未排序")+'</small><strong>'+esc(x.name)+" "+esc(code)+'</strong><em>'+esc(s?.state||state[x.stage]||"分榜")+'</em></div>'+
 text("收盤 "+num(x.close),s?"策略分 "+num(s.score):"觀察分 "+num(x.score),x.today,x.reason,x.position)+
 text(s?.action||x.next,x.notice_checked===false&&"除權息預告未核實")+
 performanceHtml(x,perf)+detail("當日依據與指標",text(x.update,x.reason,x.position)+points+
 grid({"MA5":m.ma5,"MA10":m.ma10??x.swing?.ma10,"MA20":m.ma20??x.swing?.ma20,"MA60":m.ma60,"月線五日變化":m.slope,
 "ATR14":x.atr??m.atr,"20 日漲幅 %":(x.ret??m.ret)*100,"量（股）":x.volume??m.volume,"前20日均量":m.avg,
 "量比（前20日）":m.avg?m.volume/m.avg:null,"RSI14":m.rsi,"MACD 柱":m.macd_hist,
 "OBV 20日增減":m.obv20,"近五日低點":x.low,"重評價":x.invalid})+
 text(x.supplement&&"附加指標以截至該日的連續行情補算，原始評分不變",x.next)+ (x.plans||[]).map(plan).join(""))+strategies+"</article>";
}

function render(){
 if(!snap)return;
 const groups={...snap.lists,all:Object.keys(snap.rows)};
 $("tabs").innerHTML=Object.entries(tabs).map(([key,name])=>'<button data-key="'+key+'" aria-pressed="'+(key===mode)+'">'+name+' '+groups[key].length+'</button>').join("");
 const q=$("query").value.trim().toLowerCase();
 const rows=groups[mode].map((c,i)=>({c,i})).filter(({c})=>(c+snap.rows[c].name).toLowerCase().includes(q));
 $("count").textContent="顯示 "+rows.length+" 檔";
 $("cards").innerHTML=rows.map(({c,i})=>card(c,i)).join("")||"這份名單沒有符合的個股。";
}
async function get(file){
 const res=await fetch("data/archive/"+file+".json",{cache:"no-cache"});
 if(!res.ok)throw Error(file);
 return res.json();
}
async function show(d){
 const gen=++token,i=dates.indexOf(d);
 snap=null;
 for(const k of ["cards","tabs","count","foot"])$(k).textContent="";
 $("prev").disabled=!dates.some(v=>v<d);
 $("next").disabled=!dates.some(v=>v>d);
 $("day").value=d;
 $("saved").value=d;
 if(i<0){$("stats").textContent="此日沒有快照，請從已存日期選擇。";return}
 $("stats").textContent="讀取 "+d+" …";
 try{
   const month=d.slice(0,7);
   const [data,outcomes]=await Promise.all([get(month),i===dates.length-1?{}:get(month+"-returns").catch(()=>({}))]);
   if(gen!==token)return;
   snap=data[d];
   if(snap.day!==d)throw Error("date");
   const path=outcomes?.[d];
   perf={bars:path?.bars,...Validation.sessions(d,path,dates.at(-1),dates,closes)};
   const t=snap.summary;
   $("stats").innerHTML="<strong>"+esc(d)+" 收盤</strong>　"+esc(t.pool)+" 檔掃描 · 月線上 "+esc(t.above)+" · 上漲 "+esc(t.up)+" ／ 下跌 "+esc(t.down)+
    text(perf.dates.length?"追蹤至 "+perf.dates.at(-1):i===dates.length-1?"等待下一個交易日":"後續行情尚未取得",
      !perf.calendarOK&&"交易日缺漏或未核實，不以後日替代",
      snap.status!=="ready"&&"部分行情未通過驗證，僅列當時有效結果");
   $("foot").textContent="Pstock 當日報表 "+snap.updated+" ｜ 程式 "+snap.version.slice(0,10)+" ｜ — 表示未保存或不適用。";
   render();
 }catch{
   if(gen===token){snap=null;$("stats").textContent="快照讀取失敗，請重新整理。"}
 }
}
async function init(){
 try{
   const [index,cache]=await Promise.all([get("index"),
     fetch("data/portfolio_close_cache.json",{cache:"no-cache"}).then(r=>r.ok?r.json():null).catch(()=>null)]);
   closes=Validation.benchmark(cache);
   dates=Object.keys(index).filter(Validation.validDay).sort();
   if(!dates.length)throw Error();
   $("saved").innerHTML=dates.map(d=>'<option value="'+d+'">已存 '+d+'</option>').join("");
   Object.assign($("day"),{min:dates[0],max:dates.at(-1),disabled:false});
   $("saved").onchange=$("day").onchange=e=>show(e.target.value);
   $("prev").onclick=()=>show(dates.findLast(d=>d<$("day").value));
   $("next").onclick=()=>show(dates.find(d=>d>$("day").value));
   $("query").oninput=render;
   $("tabs").onclick=e=>{if(e.target.dataset.key){mode=e.target.dataset.key;render()}};
   const params=new URLSearchParams(location.search);
   if(dates.includes(params.get("day")) && /^\d{4,6}$/.test(params.get("code"))){
     mode="all";
     $("query").value=params.get("code");
   }
   await show(dates.includes(params.get("day"))?params.get("day"):dates.at(-1));
 }catch{$("stats").textContent="目前無法取得存檔索引。"}
}
init();
