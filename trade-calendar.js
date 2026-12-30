// Shared by holdings and historical validation: scheduled exchange closures, transcribed from the official
// TWSE annual opening/closure tables (checked 2026-12-17).
// https://www.twse.com.tw/holidaySchedule/holidaySchedule?queryYear=115&response=html
// https://www.twse.com.tw/holidaySchedule/holidaySchedule?queryYear=116&response=html
// No missing quote or missing daily payload is evidence of a closure.
const portfolioDailyClosures={
  "2026":new Set(["01-01","02-12","02-13","02-15","02-16","02-17","02-18","02-19","02-20","02-27","02-28","04-03","04-04","04-05","04-06","05-01","06-19","09-25","09-28","10-09","10-10","10-25","10-26","12-25"]),
  "2027":new Set(["01-01","02-02","02-03","02-04","02-05","02-06","02-07","02-08","02-09","02-10","02-28","03-01","04-04","04-05","04-06","04-30","05-01","06-09","09-15","09-28","10-10","10-11","10-25","12-24","12-25","12-31"])
};
// 2026-07-10: TWSE closure notice dated 2026-07-09.
// https://www.twse.com.tw/rwd/zh/news/newsList?response=json&date=20260710
// 2026-10-23:
// https://www.cna.com.tw/news/afe/202610220388.aspx
const portfolioDailyExceptionalClosures=new Set(["2026-07-10","2026-10-23"]);
function portfolioDailyCalendar(day){
  if(!/^\d{4}-\d{2}-\d{2}$/.test(day||""))return {state:"unknown"};
  const date=new Date(day+"T00:00:00Z");
  if(!Number.isFinite(+date)||date.toISOString().slice(0,10)!==day)return {state:"unknown"};
  const table=portfolioDailyClosures[day.slice(0,4)];
  if(!table)return {state:"unknown"};
  if(portfolioDailyExceptionalClosures.has(day))return {state:"closed",source:"既有已核實臨時休市紀錄"};
  if(table.has(day.slice(5)))return {state:"closed",source:"證交所年度開休市表"};
  if([0,6].includes(date.getUTCDay()))return {state:"closed",source:"例行週末休市"};
  return {state:"scheduled",source:"證交所年度開休市表"};
}
function portfolioDailyPreviousScheduled(day){
  const t=new Date(day+"T00:00:00Z");
  for(let n=0;n<370;n++){
    t.setUTCDate(t.getUTCDate()-1);
    if(!Number.isFinite(+t))return null;
    const date=t.toISOString().slice(0,10),state=portfolioDailyCalendar(date).state;
    if(state==="unknown")return null;
    if(state==="scheduled")return date;
  }
  return null;
}
if(typeof module!=="undefined") module.exports={portfolioDailyCalendar,portfolioDailyPreviousScheduled};
