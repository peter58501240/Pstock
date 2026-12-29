"use strict";
(() => {
  const $ = id=>document.getElementById(id);
  const esc = v=>String(v??"—").replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const ratio = v=>Number.isFinite(v)?v.toFixed(2)+"%":"—";
  const signed = (v,suffix="%")=>!Number.isFinite(v)?"—":
    '<span class="'+(v>0?"up":v<0?"down":"")+'">'+(v>0?"+":"")+v.toFixed(2)+suffix+'</span>';
  const meter = v=>Number.isFinite(v)?ratio(v)+'<span class="meter"><i style="width:'+v+'%"></i></span>':"—";
  const price = x=>Number.isFinite(x)?Number(x.toFixed(3)):"—";
  const tabs = {
    rank: ["排名","排名越前面，後續越強嗎？","只比較當日觀察榜前 50 名，依當時名次分組。"],
    score: ["分數","高分股是否持續領先？","只比較觀察榜前 50 名的觀察分，並非全部掃描股票，也不混用兩套策略的分數。"],
    signals: ["進場訊號","出訊號後，表現有差嗎？","純觀察取前 50 名中仍需等待者。接近買點、已出訊號含榜外股票；開盤分組為已出訊號的子集。"],
    strategy: ["策略型態","哪套策略、哪種型態表現較好？","日線波段與交易機會各取當天原分榜（最多 10 檔）。型態是各榜的子集。"],
    waves: ["大波段","哪些名單較常出現波段？","以推薦收盤為基準，分別看 5 日內曾漲 5%、10 日內曾漲 10%、20 日內曾漲 15%／20%。每欄只計該期間完整樣本。"],
    risk: ["風控","超出區間後，是漲還是跌？","開盤分組報酬從次日開盤算到第 N 日收盤，剔除隔夜跳空。漲跌 5% 看期末，不把無法掛單的股票當成成交。"]
  };
  let days=[], selected=[], items=[], bench=new Map(), tab="rank", n=1, group=0, results=[], serial=0;
  const btn = (name,key,on)=>'<button type="button" data-key="'+key+'" aria-pressed="'+on+'">'+esc(name)+'</button>';
  const table = (heads,rows)=>'<table><thead><tr>'+heads.map(x=>'<th scope="col">'+esc(x)+'</th>').join("")+
    '</tr></thead><tbody>'+rows.join("")+'</tbody></table>';
  const tr = (cells,i)=>'<tr'+(i===group?' class="active"':"")+'>'+cells.map((s,j)=>j===0&&i!=null?
    '<th scope="row"><button type="button" data-group="'+i+'">'+esc(s)+'</button></th>':'<td>'+s+'</td>').join("")+'</tr>';
  const tile = (title,value,caption)=>'<div><small>'+title+'</small><b>'+value+'</b><small>'+caption+'</small></div>';
  const counted = (rate,count)=>meter(rate)+'<small>'+count+' 筆有效</small>';

  function render() {
    const unique=$("unit").value==="unique";
    const waves=tab==="waves",risk=tab==="risk";
    const all=Validation.groups(items,"rank"), signals=Validation.groups(items,"signals");
    const groups=waves?[...all,...signals.slice(0,3),...Validation.groups(items,"strategy").filter(x=>x.label.endsWith("全榜"))]:Validation.groups(items,tab);
    results=groups.map(g=>({label:g.label,...Validation.stats(g.rows,n,bench,unique)}));
    if (!results[group]) group=0;
    const top=Validation.stats(all[0].rows,n,bench,unique);
    const confirmed=Validation.stats(signals[2].rows,n,bench,unique);
    const opened=confirmed.details.filter(x=>Validation.openingLabels.slice(0,3).includes(x.opening));
    const inside=opened.filter(x=>x.opening===Validation.openingLabels[0]).length;
    const repeated=Validation.stats(items.filter(x=>x.rank),n,bench);
    $("metrics").innerHTML=tile("推薦日",selected.length+" 天",selected[0]+" – "+selected.at(-1))+
      tile("前 5 名 · "+n+" 日均報酬",signed(top.avg),top.count+" 筆有效 ／ "+top.total+" 筆")+
      tile("已出訊號 · "+n+" 日上漲率",ratio(confirmed.win),confirmed.count+" / "+confirmed.total+" 筆有效 · 推薦收盤起，非交易勝率")+
      tile("前 50 名 · 重複推薦",repeated.repeats+" 筆",repeated.size+" 檔不同股票");
    $("tabs").innerHTML=Object.entries(tabs).map(([id,t])=>btn(t[0],id,tab===id)).join("");
    $("periods").innerHTML=Validation.horizons.map(h=>btn(h+" 日",h,n===h)).join("");
    $("title").textContent=tabs[tab][1];
    $("intro").textContent=tabs[tab][2]+(tab==="signals"?
      " 已出訊號 "+confirmed.total+" 筆，開盤可判定 "+opened.length+" 筆，其中 "+inside+" 筆在區間內。開盤符合不代表成交。":"");
    const headers=waves?["分組","5日 +5%","10日 +10%","20日 +15%","20日 +20%","20日仍上漲","20日均最大跌幅","20日最差跌幅"]:
      risk?["分組","有效／總數","開盤起上漲率","開盤起均報酬","漲 ≥5%","跌 ≥5%","觸失敗線／有線","觸線後回升","未到期","缺資料"]:
      ["分組","有效／總數","上漲率","全樣本均報酬","均最大跌幅","最差跌幅","配對／有效","配對個股","配對 0050","配對超額","未到期","缺資料","重複"];

    $("table").innerHTML=table(headers,results.map((s,i)=>{
      if(waves){
        const [a,b,c]=[5,10,20].map(h=>Validation.stats(groups[i].rows,h,bench,unique));
        return tr([s.label,counted(a.hit(5),a.count),counted(b.hit(10),b.count),counted(c.hit(15),c.count),
          counted(c.hit(20),c.count),counted(c.win,c.count),signed(c.avgLow),signed(c.worst)],i);
      }
      const count=s.count+" / "+s.total;
      return tr(risk?[s.label,count,meter(s.openWin),signed(s.openAvg),s.count?s.bigUp:"—",s.count?s.bigDown:"—",
        s.stopSample?s.stopped+" / "+s.stopSample:"—",s.stopped?s.rebounds+" / "+s.stopped:"—",s.pending,s.missing]:
        [s.label,count,meter(s.win),signed(s.avg),signed(s.avgLow),signed(s.worst),s.paired+" / "+s.count,signed(s.pairedAvg),signed(s.ref),
        signed(s.excess," 點"),s.pending,s.missing,s.repeats],i);
    }));
    $("note").textContent="點選分組看明細，表格可左右滑動。"+(waves?"上方天數切換摘要及明細，波段表採固定天數；同一檔可出現在不同分組。":
      risk?"觸線以最低價 ≤ 原失敗線判定。回升＝觸線後的另一交易日最高價達推薦收盤 +5%，不推斷當天先後。最後一列涵蓋所有具有效失敗線的訊號。":
      "上漲率和報酬從推薦收盤起算。配對超額＝同一批個股平均－0050 平均（百分點），缺基準只排除該筆比較。重複是該組中同股首次以後的筆數。");
    details();
  }

  function details(){
    const s=results[group],q=$("query").value.trim().toLowerCase();
    const rows=s.details.filter(r=>(r.code+r.name).toLowerCase().includes(q)).reverse();
    $("which").textContent=s.label+" · "+n+" 日明細";
    $("hint").textContent="有效 "+s.count+" 筆，涵蓋 "+s.days+" 個推薦日｜未到期 "+s.pending+"｜缺資料 "+s.missing+
      "｜重複 "+s.repeats+"｜顯示 "+rows.length+" 筆。點股票回看當日依據。";
    $("detailRows").innerHTML=rows.length?table(
      ["推薦日","股票","當時狀態","名次／觀察分","推薦收盤","次日開盤","開盤判定","驗證完成日／進度","收盤起報酬","開盤起報酬","最高漲幅","最大跌幅","觸線日","觸線後回升"],
      rows.map(r=>{
        const link='selection-history.html?day='+r.day+'&amp;code='+encodeURIComponent(r.code);
        return tr([esc(r.day)+(r.repeat?"<small>重複</small>":""),'<a href="'+link+'">'+esc(r.code+" "+r.name)+'</a>',
          r.signal?"已出訊號":r.near?"接近買點":r.stage==="wait"?"等待":"分榜",
          esc(r.displayRank||null)+" ／ "+esc(price(r.score)),price(r.close),price(r.open),esc(r.opening||null),
          esc(r.end||r.status),signed(r.pct),signed(r.openPct),signed(r.max),signed(r.min),
          esc(r.stop||(r.end&&r.plan?.stop?"未觸及":null)),r.stop?(r.rebound?"是":"否"):"—"]);
      })):"此組沒有符合的推薦。";
  }
  async function json(path) {
    const r=await fetch("data/"+path+".json",{cache:"no-cache"});
    if(!r.ok) throw Error(path);
    return r.json();
  }

  async function load(){
    const id=++serial, left=$("from").value,right=$("to").value;
    $("content").hidden=true;
    $("notice").textContent="";
    $("status").textContent="讀取推薦與後續行情…";
    const chosen=days.filter(d=>d>=left&&d<=right);
    if(!chosen.length){
      $("status").textContent=left>right?"起日不可晚於迄日。":"所選區間沒有已存推薦。";
      return;
    }
    const all=[],ok=[],unavailable=[],missing=[];
    let partial=0;
    for(const month of new Set(chosen.map(d=>d.slice(0,7)))){
      const [data,paths]=await Promise.all([json("archive/"+month).catch(()=>null),
        json("archive/"+month+"-returns").catch(()=>null)]);
      if(id!==serial)return;
      for(const day of chosen.filter(d=>d.startsWith(month))){
        const snap=data?.[day];
        if(!snap||snap.day!==day||!snap.rows||Object.keys(snap.rows).length!==index[day]||
           !["candidates","signals","nearby","swing","lab"].every(k=>Array.isArray(snap.lists?.[k])&&
             snap.lists[k].every(c=>snap.rows[c]?.code===c))){
          unavailable.push(day);
          continue;
        }
        const entries=Validation.collect(snap,paths?.[day],days.at(-1),days,bench);
        if(day!==days.at(-1)&&(!paths?.[day]||!entries[0]?.calendarOK)) missing.push(day);
        if(snap.status!=="ready")partial++;
        all.push(...entries);
        ok.push(day);
      }
    }
    items=all;selected=ok;
    $("status").textContent="截至 "+days.at(-1)+"｜已讀取 "+ok.length+" / "+chosen.length+" 個推薦日。"+
      (partial?partial+" 日有部分股票歷史不足，只統計原有效名單。":"");
    $("notice").textContent=[ok.length<60?"未滿 60 個推薦日，先觀察，不判定策略優劣。":"",
      unavailable.length?"快照缺漏："+unavailable.join("、"):"",
      missing.length?"後續行情缺漏："+missing.join("、"):"",
      bench.size?"":"0050 暫無資料，超額報酬留空。"].filter(Boolean).join(" ");
    if(!items.length)return;
    n=Validation.horizons.filter(h=>items.some(r=>r.dates.length>=h)).at(-1)||1;
    group=0;
    $("query").value="";
    render();
    $("content").hidden=false;
  }

  let index;
  function fail(){
    $("content").hidden=true;
    $("status").textContent="無法讀取完整資料，請重新整理或縮小日期範圍。";
  }
  $("filters").onsubmit=e=>{e.preventDefault();load().catch(fail)};
  $("tabs").onclick=e=>{
    const k=e.target.dataset.key;
    if(tabs[k]){tab=k;group=0;$("query").value="";render()}
  };
  $("periods").onclick=e=>{if(e.target.dataset.key){n=Number(e.target.dataset.key);render()}};
  $("table").onclick=e=>{
    if(e.target.dataset.group!=null){
      group=Number(e.target.dataset.group);$("query").value="";
      $("table").querySelectorAll("tbody tr").forEach((r,i)=>r.classList.toggle("active",i===group));
      details();$("which").scrollIntoView({block:"start"});
    }
  };
  $("query").oninput=details;
  $("unit").onchange=()=>{if(items.length)render()};
  async function start(){
    const [data,cache]=await Promise.all([json("archive/index"),json("portfolio_close_cache").catch(()=>null)]);
    index=data;
    days=Object.keys(index).filter(Validation.validDay).sort();
    if(!days.length){$("status").textContent="尚無已存推薦。";return}
    bench=Validation.benchmark(cache);
    for(const el of [$("from"),$("to")])Object.assign(el,{min:days[0],max:days.at(-1)});
    $("from").value=days.at(-120)||days[0];
    $("to").value=days.at(-1);
    $("apply").disabled=false;
    await load();
  }
  start().catch(fail);
})();
