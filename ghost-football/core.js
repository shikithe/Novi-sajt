'use strict';
(function(root){
const cents=n=>Math.round((n+Number.EPSILON)*100)/100;
const dateKey=(s=new Date())=>new Intl.DateTimeFormat('sv-SE',{timeZone:'Europe/Berlin',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date(s));
// Fixed daily basis; integer cents guarantee exact 65/35 allocation.
function allocation(bankBasis){
  if(typeof bankBasis!=='number'||!Number.isFinite(bankBasis)||bankBasis<0)throw Error('Invalid bank basis');
  const bankCents=Math.round(bankBasis*100);
  const dailyCents=Math.round(bankCents/10);
  const fixeviCents=Math.round(dailyCents*65/100);
  return {bankBasis:bankCents/100,daily:dailyCents/100,Fixevi:fixeviCents/100,Golovi:(dailyCents-fixeviCents)/100};
}
function stakeFor(t){
  if(t.bankBasis!==undefined&&['Fixevi','Golovi'].includes(t.name))return allocation(t.bankBasis)[t.name];
  if(typeof t.stake!=='number'||!Number.isFinite(t.stake)||t.stake<0)throw Error('Invalid ticket stake');
  return cents(t.stake);
}
function dailyPlan(data,today=dateKey()){
  const current=data.tickets.filter(t=>t.date===today);
  const prior=current.find(t=>Number.isFinite(t.bankBasis));
  const basis=prior?prior.bankBasis:Math.max(0,totals(data,today).available);
  if(current.some(t=>t.bankBasis!==undefined&&t.bankBasis!==basis))throw Error('Conflicting daily basis');
  return allocation(basis);
}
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
  const stake=stakeFor(t);
  const payout=state==='lost'?0:state==='pending'?null:cents(stake*odds);
  return {state,odds,stake,payout,profit:payout===null?null:cents(payout-stake)};
}
function archiveAt(t){
  if(!t.legs.every(l=>['final','void'].includes(l.status)&&l.endedAt&&Number.isFinite(Date.parse(l.endedAt))))return null;
  return new Date(Math.max(...t.legs.map(l=>Date.parse(l.endedAt)))+3600000).toISOString();
}
function totals(data,today=dateKey()){
  let bank=data.initialBank, reserved=0,daily=0,monthly=0,stake=0;
  const seen=new Set();
  for(const t of data.tickets){
    const key=t.date&&['Fixevi','Golovi'].includes(t.name)?t.date+'|'+t.name:t.id;
    if(key){if(seen.has(key))throw Error('Duplicate ticket: '+key);seen.add(key);}
    const c=calc(t);
    if(t.date===today)stake+=c.stake;
    if(c.profit===null){reserved+=c.stake;continue;}
    bank+=c.profit;
    const d=t.settledAt?dateKey(t.settledAt):null;
    if(d===today)daily+=c.profit;
    if(d&&d.slice(0,7)===today.slice(0,7))monthly+=c.profit;
  }
  return {bank:cents(bank),available:cents(bank-reserved),reserved:cents(reserved),daily:cents(daily),monthly:cents(monthly),stake:cents(stake)};
}
// Preflight only for new publications; never rewrite historical tickets.
function validatePublication(data,newTickets,today=dateKey(),now=Date.now()){
 if(!Array.isArray(newTickets)||newTickets.length<1||newTickets.length>2)throw Error('Expected one or two new tickets');
 const plan=dailyPlan(data,today),existing=data.tickets.filter(t=>t.date===today);
 const names=new Set(existing.map(t=>t.name)),ids=new Set(data.tickets.map(t=>t.id)),markets=new Set();
 const marketKey=l=>l.espn?.eventId?l.espn.league+'|'+l.espn.eventId+'|'+l.tip:[l.home,l.away,l.kickoff,l.tip].map(v=>String(v).trim().toLowerCase()).join('|');
 for(const t of existing)for(const l of t.legs)markets.add(marketKey(l));
 let debit=0;
 for(const t of newTickets){
  if(!['Fixevi','Golovi'].includes(t.name)||t.date!==today||t.id!==today+'-'+t.name.toLowerCase()||names.has(t.name)||ids.has(t.id))throw Error('Invalid or duplicate daily ticket');
  if(!Number.isFinite(t.bankBasis)||t.bankBasis<=0||t.bankBasis!==plan.bankBasis||!Number.isFinite(t.stake)||t.stake<=0||t.stake!==plan[t.name])throw Error('Missing, zero or incorrect stake');
  if(!Array.isArray(t.legs)||t.legs.length!==2)throw Error('Exactly two legs required');
  let product=1;const fixtures=new Set();
  for(const l of t.legs){
   const fixture=[l.home,l.away,l.kickoff].map(v=>String(v??'').trim().toLowerCase()).join('|');
   if(!l.home||!l.away||!l.league||!Number.isFinite(Date.parse(l.kickoff))||Date.parse(l.kickoff)<=now||fixtures.has(fixture))throw Error('Invalid, duplicate or started fixture');
   if(!(t.name==='Golovi'?['3+']:['1','X','2','3+','GG']).includes(l.tip)||!Number.isFinite(l.odds)||l.odds<=1||!l.oddsSource)throw Error('Invalid market or odds');
   if(markets.has(marketKey(l)))throw Error('Duplicate fixture market');
   fixtures.add(fixture);markets.add(marketKey(l));product*=l.odds;
  }
  if(product<2-1e-10||product>3+1e-10)throw Error('Combined odds must be 2–3');
  names.add(t.name);ids.add(t.id);debit=cents(debit+t.stake);
 }
 if(debit>totals(data,today).available)throw Error('Insufficient virtual funds');
 return {bankBasis:plan.bankBasis,debit,availableAfter:cents(totals(data,today).available-debit)};
}
const api={cents,dateKey,allocation,stakeFor,dailyPlan,legState,calc,archiveAt,totals,validatePublication};
if(typeof module!=='undefined')module.exports=api;else root.Ghost=api;
})(typeof globalThis!=='undefined'?globalThis:this);
