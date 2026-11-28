'use strict';
// Poll selected matches only; never collect odds or choose tips.
const fs=require('node:fs/promises');
const path=require('node:path');
const G=require('./core.js');
const file=path.join(__dirname,'data.json');
const leagues=new Set(['eng.1','ger.1','esp.1','ita.1','fra.1','por.1','ned.1','sco.1','svk.1','pol.1','srb.1','bel.1']);
async function readEvents(league,kickoff){
 const day=new Date(kickoff).toISOString().slice(0,10).replace(/-/g,'');
 const u='https://site.api.espn.com/apis/site/v2/sports/soccer/'+league+'/scoreboard?dates='+day+'&limit=100';
 const res=await fetch(u,{signal:AbortSignal.timeout(15000),headers:{'Accept':'application/json'}});
 if(!res.ok)throw Error('ESPN HTTP '+res.status);
 const j=await res.json(); if(!Array.isArray(j.events))throw Error('Missing events'); return j.events;
}
function apply(l,e,now){
 if(String(e.id)!==String(l.espn.eventId))throw Error('Wrong event');
 const c=e.competitions?.[0],h=c?.competitors?.find(x=>x.homeAway==='home'),a=c?.competitors?.find(x=>x.homeAway==='away');
 if(!h||!a||String(h.team?.id)!==String(l.espn.homeId)||String(a.team?.id)!==String(l.espn.awayId))throw Error('Team ID mismatch');
 const type=(c.status||e.status)?.type||{},status=c.status||e.status||{};
 let state;
 if(['STATUS_CANCELED','STATUS_CANCELLED'].includes(type.name))state='void';
 else if(['STATUS_POSTPONED','STATUS_SUSPENDED','STATUS_ABANDONED'].includes(type.name))state='delayed';
 else if(type.completed===true&&['STATUS_FINAL','STATUS_FULL_TIME','STATUS_FULL_TIME_REGULATION'].includes(type.name))state='final';
 else if(type.state==='in')state=type.name==='STATUS_HALFTIME'?'half':'live';
 else if(type.state==='pre')state='scheduled';
 else throw Error('Unrecognized status '+type.name);
 const parse=v=>v!==null&&v!==undefined&&/^\d+$/.test(String(v))?Number(v):null;
 const hs=parse(h.score),as=parse(a.score);
 if(['live','half','final'].includes(state)&&(hs===null||as===null))throw Error('Missing score');
 const out={...l,status:state,homeScore:['live','half','final'].includes(state)?hs:null,awayScore:['live','half','final'].includes(state)?as:null,clock:status.displayClock||type.shortDetail||type.detail||'',updatedAt:now};
 if(['final','void'].includes(state)){
   out.endedAt=['final','void'].includes(l.status)&&l.endedAt?l.endedAt:now;
   out.endedAtBasis='first-confirmed-observation';
 }else{delete out.endedAt;delete out.endedAtBasis;}
 return out;
}
async function run(){
 const data=JSON.parse(await fs.readFile(file,'utf8')), now=new Date().toISOString(),cache=new Map();
 let changed=false,errors=0;
 for(const t of data.tickets){
   const old=G.calc(t);
   for(let i=0;i<t.legs.length;i++){
     const l=t.legs[i];
     // Continue checking completed fixtures for 48h for potential corrections.
     if(l.endedAt&&Date.now()-Date.parse(l.endedAt)>172800000)continue;
     if(!l.espn||!leagues.has(l.espn.league)||!l.espn.eventId||!l.espn.homeId||!l.espn.awayId){console.warn('Missing verified mapping:',l.home,l.away);errors++;continue;}
     if(Date.now()<Date.parse(l.kickoff)-900000)continue;
     try{
       const key=l.espn.league+'|'+new Date(l.kickoff).toISOString().slice(0,10);
       if(!cache.has(key))cache.set(key,readEvents(l.espn.league,l.kickoff));
       const ev=(await cache.get(key)).find(e=>String(e.id)===String(l.espn.eventId));
       if(!ev)throw Error('Event absent; no result inferred');
       const next=apply(l,ev,now);
       const {updatedAt:oldTime,...a}=l,{updatedAt:newTime,...b}=next;
       if(JSON.stringify(a)!==JSON.stringify(b)||!oldTime||Date.now()-Date.parse(oldTime)>300000){t.legs[i]=next;changed=true;}
     }catch(e){console.warn(l.home,l.away,String(e));errors++;}
   }
   const next=G.calc(t);
   if(next.state==='pending'){if(t.settledAt){delete t.settledAt;changed=true;}}
   else if(!t.settledAt||old.state==='pending'){t.settledAt=now;changed=true;}
   if(old.state!==next.state||old.profit!==next.profit){
     t.history??=[];t.history.push({at:now,previous:old.state,current:next.state,oldProfit:old.profit,newProfit:next.profit});changed=true;
   }
 }
 if(changed){data.updatedAt=now;await fs.writeFile(file+'.tmp',JSON.stringify(data,null,2)+'\n');await fs.rename(file+'.tmp',file);}
 console.log('Ghost live poll:',{changed,errors,tickets:data.tickets.length});
}
if(require.main===module)run().catch(e=>{console.error(e);process.exitCode=1;});
module.exports={apply};
