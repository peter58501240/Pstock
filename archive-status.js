(async()=>{
 const box=document.getElementById("retryStatus");
 try {
   const r=await fetch("https://raw.githubusercontent.com/peter58501240/Pstock/archive-history/retry.json?v="+Math.floor(Date.now()/60000),{cache:"no-store"});
   if(!r.ok)return;
   const s=await r.json();
   if(!["waiting","failed"].includes(s.status))return;
   const when=new Date(s.next).toLocaleString("zh-TW",{timeZone:"Asia/Taipei",hour12:false});
   box.textContent=s.day+(s.status==="failed"?" 更新未完整（已補跑 3 次，仍有資料或存檔失敗）":
      " 部分資料或存檔待確認，等待第 "+s.attempt+"/3 次重試，台灣時間 "+when+" 後。")+" 已存名單仍可查看。";
   box.hidden=false;
 }catch{/* An unavailable status endpoint must not block archived selections. */}
})();
