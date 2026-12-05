'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {proposal}=require('./tickets.cjs');
const Ghost=require('../core.js');

const date='2026-12-04';
const now=date+'T09:00:00+01:00';
const source='https://example.test/isolated-test-only';
const markets=['1','X','2','3+','GG'];
const initial=()=>({initialBank:10000,tickets:[]});
function fixture(n, tip, odds=1.5) {
  const teams={home:'Test home '+n,away:'Test away '+n,league:'Test league',kickoff:date+'T20:00:00+01:00'};
  const sourceData={source,checkedAt:now};
  const analysis={comment:'Test form and absence commentary',markets:{},lastFive:{},venue:{},absences:{}};
  for (const side of ['home','away']) {
    analysis.lastFive[side]=Array.from({length:5},(_,i)=>({date:'2026-11-'+(20-i),opponent:'Test opponent '+i,venue:side,gf:1,ga:1,source}));
    analysis.venue[side]={sample:5,gf:5,ga:5,source};
    analysis.absences[side]={...sourceData,players:[],summary:'Isolated test data'};
  }
  for (const market of markets) {
    const p={'1':0.66,'X':0.22,'2':0.12,'GG':0.63,'3+':0.68}[market];
    analysis.markets[market]={probability:p,modelProbability:p,modelSource:source,modelProvider:'test',
      for:['Test evidence'],against:['Test limitations'],rationale:'Isolated test decision',uncertainty:'medium',selected:market===tip};
  }
  return {id:'test-'+n,...teams,matchStatus:'scheduled',status:'complete',ineligibleForPublication:false,
    odds:{[tip]:{value:odds,type:'bookmaker',provider:'Test bookmaker',...sourceData}},analysis,
    publicationReview:{...teams,...sourceData,status:'scheduled',absencesSources:[source],lineupsSources:[source]}};
}
function input() {
  const fixtures=[fixture(1,'1'),fixture(2,'1'),fixture(3,'3+'),fixture(4,'3+')];
  return {now,data:initial(),checkpoint:{date,mode:'test',fixtures,coverage:Array.from({length:12},(_,i)=>({
    league:i?'Test league '+i:'Test league',status:i?'no_matches':'covered',matchCount:i?0:4})),publication:{}}};
}
function resampleTime(x,at) {
  x.now=at;
  for (const f of x.checkpoint.fixtures) {
    f.publicationReview.checkedAt=at;
    for (const q of Object.values(f.odds)) q.checkedAt=at;
  }
}
test('both tickets pass existing core without mutating ledger or checkpoint',()=>{
  const x=input(), before=JSON.stringify(x), p=proposal(x);
  assert.deepEqual(p.tickets.map(t=>[t.name,t.stake,t.bankBasis]),[['Fixevi',650,10000],['Golovi',350,10000]]);
  assert.equal(new Set(p.tickets.flatMap(t=>t.legs.map(l=>l.fixtureId))).size,4);
  assert.equal(p.validation.debit,1000); assert.equal(p.bankAfter.reserved,1000);
  assert.equal(p.bankAfter.available,9000); assert.equal(JSON.stringify(x),before);
  assert.deepEqual(Ghost.validatePublication(x.data,p.tickets,date,Date.parse(now)),p.validation);
});
test('independent publication freezes first bank basis, preserves open reservation and suppresses duplicates',()=>{
  const x=input(), first=proposal({...x,names:['Golovi']});
  x.data.tickets.push(first.tickets[0]);
  const second=proposal(x);
  assert.deepEqual(second.tickets.map(t=>[t.name,t.stake,t.bankBasis]),[['Fixevi',650,10000]]);
  assert.equal(second.bankBefore.reserved,350);
  x.data.tickets.push(second.tickets[0]);
  assert.deepEqual(proposal(x).tickets,[]);
  x.data.tickets.push(second.tickets[0]); assert.throws(()=>proposal(x),/history/);
});
test('partial coverage requires reason and public note, missing coverage does not count as zero',()=>{
  const x=input(); x.checkpoint.coverage[10].status='unavailable';
  assert.equal(proposal(x).tickets.length,0);
  x.checkpoint.publication.coverageDecision={sufficient:true,reason:'Four confirmed test games were individually researched'};
  const p=proposal(x);assert.equal(p.tickets.length,2);
  assert.match(p.tickets[0].legs[0].analysis,/Nepotpuna pokrivenost: 4\/4.*nije potvrđen/);
});
test('published stakes unchanged when source is fair, stale or kickoff recheck differs',()=>{
  for (const bad of [f=>{f.odds['3+'].type='fair';},f=>{f.odds['3+'].checkedAt='2026-12-04T08:30:00+01:00';},
      f=>{f.publicationReview.away='Wrong test team';},f=>{f.publicationReview.lineupsSources=[];},
      f=>{f.analysis.markets.X.against=[];},f=>{f.status='partial';},f=>{f.matchStatus='postponed';}]) {
    const x=input();bad(x.checkpoint.fixtures[3]);
    const p=proposal({...x,names:['Golovi']});assert.equal(p.tickets.length,0);assert.equal(p.bankAfter.reserved,0);
  }
});
test('60 minute boundary, regular deadline and justified extension apply by Berlin time',()=>{
  let x=input(); const f=x.checkpoint.fixtures[3];
  f.kickoff=f.publicationReview.kickoff=date+'T09:59:59+01:00';
  assert.equal(proposal({...x,names:['Golovi']}).tickets.length,0);
  f.kickoff=f.publicationReview.kickoff=date+'T10:00:00+01:00';
  assert.equal(proposal({...x,names:['Golovi']}).tickets.length,1);
  x=input();resampleTime(x,date+'T14:15:00+01:00');assert.equal(proposal(x).tickets.length,0);
  x.checkpoint.publication.extensions=[13,14].map(hour=>({hour,at:date+'T'+hour+':02:00+01:00',reason:'Isolated research updated'}));
  assert.equal(proposal(x).tickets.length,2);
  resampleTime(x,date+'T15:00:01+01:00');assert.equal(proposal(x).tickets.length,0);
});
test('same fixture market cannot appear twice, no same fixture twice on a ticket, no rounded admission',()=>{
  const x=input();x.checkpoint.fixtures=x.checkpoint.fixtures.slice(2);
  x.checkpoint.coverage[0].matchCount=2;
  assert.equal(proposal(x).tickets.length,1);
  x.checkpoint.fixtures[0].odds['3+'].value=1.599;
  x.checkpoint.fixtures[1].odds['3+'].value=1.25;
  assert.equal(proposal(x).tickets.length,0);
  x.checkpoint.fixtures[0].odds['3+'].value=1.6;
  assert.equal(proposal(x).tickets.length,1);
  Object.assign(x.checkpoint.fixtures[1],{home:x.checkpoint.fixtures[0].home,away:x.checkpoint.fixtures[0].away});
  Object.assign(x.checkpoint.fixtures[1].publicationReview,{home:x.checkpoint.fixtures[0].home,away:x.checkpoint.fixtures[0].away});
  assert.equal(proposal(x).tickets.length,0);
});
test('rank produces alternatives but never prepares a publication; production refuses test checkpoint',()=>{
  const x=input();delete x.checkpoint.fixtures[3].publicationReview;
  const r=proposal({...x,phase:'rank'});assert.equal(r.ranked.length,2);assert.equal(r.tickets.length,0);
  assert.throws(()=>proposal({...x,phase:'publish'}),/production checkpoint/);
  x.checkpoint.mode='production';assert.equal(proposal({...x,phase:'publish',names:['Golovi']}).tickets.length,0);
});
test('available funds respect unresolved pre-existing stake when using copied production ledger',()=>{
  const x=input(), local=path.join(__dirname,'..','data.json');
  x.data=JSON.parse(fs.readFileSync(local,'utf8'));
  // Use a simulated later date only; historical accounts may gain tickets after this code ships.
  const base={...x.data,tickets:x.data.tickets.filter(t=>t.date<date)};
  const opening=Ghost.totals(base,date);
  const p=proposal({...x,data:base});
  assert.equal(p.bankBefore.available,opening.available);
  assert.equal(p.bankBefore.reserved,opening.reserved);
  for(const t of p.tickets) assert.equal(t.stake,Ghost.allocation(p.bankBefore.available)[t.name]);
});

test('only matched as-of official evidence blocks production; ranked simulation remains available',()=>{
  const x=input();
  x.checkpoint.mode='production';
  const last='2026-12-03T18:00:00+01:00';
  const prior={id:'2026-12-03-fixevi',date:'2026-12-03',name:'Fixevi',bankBasis:10000,stake:650,
    legs:[{home:'Old',away:'Visit',league:'Test league',kickoff:last,tip:'1',odds:1.5,status:'scheduled'},
      {home:'Other',away:'Away',league:'Test league',kickoff:last,tip:'GG',odds:1.5,status:'scheduled'}]};
  x.data.tickets.push(prior);
  const fact={ticketId:prior.id,home:'Old',away:'Visit',kickoff:last,status:'final',homeScore:3,awayScore:0,source,checkedAt:now};
  assert.equal(proposal({...x,phase:'publish'},[]).tickets.length,2);
  assert.equal(proposal({...x,phase:'publish'},[{...fact,home:'Different team'}]).tickets.length,2);
  assert.equal(proposal({...x,phase:'publish'},[{...fact,checkedAt:date+'T12:00:00+01:00'}]).tickets.length,2);
  const held=proposal({...x,phase:'publish'},[fact]);
  assert.equal(held.tickets.length,0);assert.equal(held.financialHold,true);assert.equal(held.ledgerConflicts.length,1);
  assert.equal(proposal(x,[fact]).tickets.length,2);assert.equal(proposal({...x,phase:'rank'},[fact]).ranked.length,2);
  Object.assign(prior.legs[0],{status:'final',homeScore:3,awayScore:0});
  assert.equal(proposal({...x,phase:'publish'},[fact]).tickets.length,2);
});
