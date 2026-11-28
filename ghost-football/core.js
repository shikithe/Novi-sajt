'use strict';
(function(root){
const cents=n=>Math.round((n+Number.EPSILON)*100)/100;
const dateKey=(s=new Date())=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Berlin',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(s));
function legState(l){
  if(l.status==='void')return 'void';
  if(!['live','half','final'].includes(l.status)||!Number.isInteger(l.homeScore)||!Number.isInteger(l.awayScore))return 'pending';
  const h=l.homeScore,a=l.awayScore;
  if(l.tip==='GG'&&h>0&&a>0)return 'won';
  if(l.tip==='3+'&&h+a>=3)return 'won';
  if(l.status!=='final')return 'pending';
  return ((l.tip==='1'&&h>a)||(l.tip==='X'&&h===a)||(l.tip==='2'&&h<a))?'won':'lost';
}
function calc(t){
  const states=t.legs.map(legState),odds=t.legs.reduce((p,l,i)=>p*(states[i]==='void'?1:Number(l.odds)),1);
  const state=states.includes('lost')?'lost':states.every(x=>x==='void')?'void':states.every(x=>x==='won'||x==='void')?'won':'pending';
  const payout=state==='lost'?0:state==='pending'?null:cents(t.stake*odds);
  return {state,odds,payout,profit:payout===null?null:cents(payout-t.stake)};
}
function archiveAt(t){
  if(!t.legs.every(l=>['final','void'].includes(l.status)&&l.endedAt&&Number.isFinite(Date.parse(l.endedAt))))return null;
  return new Date(Math.max(...t.legs.map(l=>Date.parse(l.endedAt)))+3600000).toISOString();
}
function totals(data,today=dateKey()){
  let bank=data.initialBank, reserved=0,daily=0,monthly=0,stake=0;
  for(const t of data.tickets){
    const c=calc(t);
    if(t.date===today)stake+=t.stake;
    if(c.profit===null){reserved+=t.stake;continue;}
    bank+=c.profit;
    const d=t.settledAt?dateKey(t.settledAt):null;
    if(d===today)daily+=c.profit;
    if(d&&d.slice(0,7)===today.slice(0,7))monthly+=c.profit;
  }
  return {bank:cents(bank),available:cents(bank-reserved),reserved:cents(reserved),daily:cents(daily),monthly:cents(monthly),stake:cents(stake)};
}
const api={cents,dateKey,legState,calc,archiveAt,totals};
if(typeof module!=='undefined')module.exports=api;else root.Ghost=api;
})(typeof globalThis!=='undefined'?globalThis:this);
