'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),G=require('./core.js'),{apply}=require('./live.js');
const l=(tip,h,a,status='live',odds=1.5)=>({tip,homeScore:h,awayScore:a,status,odds});
test('GG and 3+ win early and VAR reversal reopens',()=>{assert.equal(G.legState(l('GG',1,1)),'won');assert.equal(G.legState(l('3+',2,1)),'won');assert.equal(G.legState(l('3+',1,1)),'pending');});
test('1X2 only at final',()=>{assert.equal(G.legState(l('1',3,0)),'pending');assert.equal(G.legState(l('1',3,0,'final')),'won');assert.equal(G.legState(l('X',1,0,'final')),'lost');});
test('loss overrides pending and void changes effective odds',()=>{assert.equal(G.calc({stake:650,legs:[l('1',0,1,'final'),l('2',0,1)]}).profit,-650);assert.equal(G.calc({stake:350,legs:[l('GG',null,null,'void'),l('3+',3,0)]}).payout,525);assert.equal(G.calc({stake:350,legs:[l('GG',null,null,'void'),l('3+',null,null,'void')]}).profit,0);});
test('bank is not double debited',()=>{const t={date:'2026-11-29',stake:650,legs:[l('1',1,0,'final'),l('2',0,1,'final')],settledAt:'2026-11-29T19:00:00Z'};const r=G.totals({initialBank:10000,tickets:[t,{date:t.date,stake:350,legs:[l('GG',0,0),l('3+',0,0)]}]},t.date);assert.equal(r.bank,10812.5);assert.equal(r.daily,812.5);assert.equal(r.available,10462.5);assert.equal(r.stake,1000);});
test('archive one hour after latest terminal observation',()=>{assert.equal(G.archiveAt({legs:[{status:'final',endedAt:'2026-11-29T17:00:00Z'},{status:'void',endedAt:'2026-11-29T18:00:00Z'}]}),'2026-11-29T19:00:00.000Z');assert.equal(G.archiveAt({legs:[{status:'live'}]}),null);});
test('live mapping rejects mismatched team and handles official status',()=>{const m={espn:{eventId:'1',homeId:'2',awayId:'3'},tip:'GG',odds:1.5};const e={id:'1',competitions:[{competitors:[{homeAway:'home',team:{id:'2'},score:'1'},{homeAway:'away',team:{id:'3'},score:'1'}],status:{type:{name:'STATUS_IN_PROGRESS',state:'in'},displayClock:"10'"}}]};assert.equal(G.legState(apply(m,e,'2026-11-29T12:00:00Z')),'won');assert.throws(()=>apply({...m,espn:{...m.espn,homeId:'9'}},e,'2026-11-29T12:00:00Z'));});

test('mapping requires exactly one fixture, both teams, correct orientation, and kickoff',()=>{
 const {resolveMapping}=require('./live.js');
 const l={home:'Leeds',away:'Coventry',kickoff:'2026-11-28T16:00:00+01:00'};
 const e={id:'test-event',date:'2026-11-28T15:00:00Z',competitions:[{competitors:[{homeAway:'home',team:{id:'test-home',displayName:'Leeds United'}},{homeAway:'away',team:{id:'test-away',displayName:'Coventry City'}}]}]};
 assert.deepEqual(resolveMapping(l,[e],'eng.1'),{league:'eng.1',eventId:'test-event',homeId:'test-home',awayId:'test-away'});
 assert.throws(()=>resolveMapping(l,[e,e],'eng.1'));
 assert.throws(()=>resolveMapping({...l,home:'Coventry',away:'Leeds'},[e],'eng.1'));
 assert.throws(()=>resolveMapping({...l,kickoff:'2026-11-29T16:00:00+01:00'},[e],'eng.1'));
});

test('automatic 10% stake, fixed 65/35, and exact cent allocation',()=>{
 assert.deepEqual(G.allocation(10000),{bankBasis:10000,daily:1000,Fixevi:650,Golovi:350});
 assert.equal(G.allocation(9000).Fixevi,585);
 const p=G.allocation(10000.05);assert.equal(G.cents(p.Fixevi+p.Golovi),p.daily);
});
test('daily basis stays fixed after first publication and stake is not debited twice',()=>{
 const t={id:'a',name:'Fixevi',date:'2026-11-29',bankBasis:10000,stake:999,legs:[l('1',0,0),l('2',0,0)]};
 const d={initialBank:10000,tickets:[t]};
 assert.equal(G.totals(d,t.date).available,9350);
 assert.equal(G.dailyPlan(d,t.date).Golovi,350);
 d.tickets.push({...t,id:'b',name:'Golovi',legs:[l('GG',0,0),l('3+',0,0)]});
 assert.equal(G.totals(d,t.date).available,9000);
 assert.equal(G.dailyPlan(d,'2026-11-30').daily,900);
 assert.equal(G.totals(d,t.date).available,9000);
 assert.throws(()=>G.totals({...d,tickets:[...d.tickets,t]},t.date));
 t.legs=[l('1',0,1,'final'),l('2',0,0)];assert.equal(G.totals(d,t.date).available,9000);
 t.legs=[l('1',1,0,'final'),l('2',0,1,'final')];assert.equal(G.totals(d,t.date).available,10462.5);
});

test('live clock stays armed for future fixtures and wakes at kickoff',()=>{
 const {nextPollDelay}=require('./live.js');
 const kickoff='2026-11-29T15:00:00+01:00', k=Date.parse(kickoff);
 const data={tickets:[{legs:[{kickoff,status:'scheduled'}]}]};
 assert.equal(nextPollDelay(data,k-5*3600000),300);
 assert.equal(nextPollDelay(data,k-15*60000),60);
 assert.equal(nextPollDelay(data,k-23000),23);
 assert.equal(nextPollDelay(data,k),60);
 assert.equal(nextPollDelay(data,k+10*60000),60);
 data.tickets[0].legs[0].status='live';
 assert.equal(nextPollDelay(data,k+90*60000),60);
 data.tickets[0].legs[0].status='final';
 assert.equal(nextPollDelay(data,k+90*60000),null);
});

test('new Ghost publication requires valid positive stake and updated markets',()=>{
 const day='2026-12-02',now=Date.parse(day+'T09:00:00+01:00'),d={initialBank:10000,tickets:[]};
 const leg=(home,away,tip,odds=1.5)=>({home,away,tip,odds,league:'La Liga',kickoff:day+'T20:00:00+01:00',oddsSource:'https://example.test/odds',status:'scheduled'});
 const a={id:day+'-fixevi',date:day,name:'Fixevi',bankBasis:10000,stake:650,legs:[leg('A','B','GG'),leg('C','D','3+')]};
 const b={id:day+'-golovi',date:day,name:'Golovi',bankBasis:10000,stake:350,legs:[leg('E','F','3+'),leg('G','H','3+')]};
 assert.deepEqual(G.validatePublication(d,[a,b],day,now),{bankBasis:10000,debit:1000,availableAfter:9000});
 assert.throws(()=>G.validatePublication(d,[{...a,stake:0}],day,now));
 assert.throws(()=>G.validatePublication(d,[{...a,stake:1}],day,now));
 assert.throws(()=>G.validatePublication(d,[{...b,legs:[leg('E','F','GG'),b.legs[1]]}],day,now));
 assert.throws(()=>G.validatePublication(d,[{...a,legs:[leg('A','B','1',1.03),a.legs[1]]}],day,now));
 assert.throws(()=>G.validatePublication(d,[a,{...b,legs:[a.legs[1],b.legs[1]]}],day,now));
 assert.throws(()=>G.validatePublication({...d,tickets:[a]},[a],day,now));
 assert.throws(()=>G.validatePublication(d,[a],day,Date.parse(day+'T21:00:00+01:00')));
 assert.equal(G.validatePublication({...d,tickets:[a]},[b],day,now).availableAfter,9000);
});

test('Champions League uses the verified scoreboard and normal settlement',()=>{
 const {leagueFor,resolveMapping}=require('./live.js');
 const l={home:'LASK',away:'Fenerbahçe',league:'UEFA Champions League',
  kickoff:'2026-12-09T21:00:00+01:00',tip:'GG',odds:1.5,status:'scheduled'};
 const league=leagueFor(l);
 assert.equal(league,'uefa.champions');
 assert.equal(leagueFor({...l,espn:{league}}),league);
 assert.equal(leagueFor({...l,league:'Liga šampiona'}),league);
 assert.throws(()=>leagueFor({...l,league:'UEFA Europa League'}),/Unsupported league/);
 const event={id:'test-ucl',date:'2026-12-09T20:00:00Z',competitions:[{
  competitors:[
   {homeAway:'home',team:{id:'home-id',displayName:'LASK Linz'},score:'1'},
   {homeAway:'away',team:{id:'away-id',displayName:'Fenerbahce'},score:'1'},
  ],status:{type:{name:'STATUS_FULL_TIME',completed:true,state:'post'},displayClock:'FT'},
 }]};
 const espn=resolveMapping(l,[event],league);
 const settled=apply({...l,espn},event,'2026-12-09T22:55:00+01:00');
 assert.deepEqual(espn,{league,eventId:'test-ucl',homeId:'home-id',awayId:'away-id'});
 assert.equal(settled.status,'final');
 assert.equal(G.legState(settled),'won');
 assert.equal(G.calc({stake:100,legs:[settled]}).profit,50);
 assert.equal(G.archiveAt({legs:[settled]}),'2026-12-09T22:55:00.000Z');
});
