'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const {proposal} = require('../../engine/tickets.cjs');

const leagues = [
  'Premier League', 'Bundesliga', 'La Liga', 'Serie A', 'Ligue 1', 'Primeira Liga',
  'Eredivisie', 'Scottish Premiership', 'Niké liga', 'Ekstraklasa', 'SuperLiga Srbije',
  'Belgian Pro League', 'Süper Lig', 'UEFA Champions League', 'UEFA Europa League',
  'UEFA Conference League',
];
const day = '2026-12-09';
const now = day + 'T11:00:00+01:00';
const source = 'https://example.test/isolated-test-only';

function fixture() {
  const markets = Object.fromEntries(['1','X','2','3+','GG'].map(tip => [tip, {
    probability:0.5, modelProbability:0.5, modelProvider:'test', modelSource:source, for:['test'], against:['test'],
    uncertainty:'test', rationale:'test', selected:true,
  }]));
  return {id:'test-fixture',status:'complete',matchStatus:'scheduled',
    league:'UEFA Conference League',home:'Home',away:'Away',kickoff:day+'T20:00:00+01:00',
    analysis:{comment:'test',markets,venue:{home:{},away:{}},absences:{home:{},away:{}},
      lastFive:{home:Array(5).fill({}),away:Array(5).fill({})}},
    odds:Object.fromEntries(Object.keys(markets).map(tip => [tip, {
      type:'bookmaker',value:1.6,source,provider:'test',checkedAt:now,
    }])),
  };
}

function input() {
  const f = fixture();
  return {data:{initialBank:10000,tickets:[]},now,phase:'rank',
    checkpoint:{date:day,mode:'test',fixtures:[f],coverage:leagues.map(league => ({
      league, status:league===f.league?'covered':'no_matches',matchCount:Number(league===f.league),
    }))}};
}

test('requires the exact competition set and reconciles counts per league', () => {
  const a = input();
  assert.equal(proposal(a,[]).coverage.countKnown,true);
  a.checkpoint.coverage[0].league = leagues[1];
  assert.equal(proposal(a,[]).coverage.countKnown,false);
  a.checkpoint.coverage[0].league = leagues[0];
  a.checkpoint.coverage[0].status = 'covered';
  a.checkpoint.coverage[0].matchCount = 1;
  a.checkpoint.coverage[15].status = 'no_matches';
  a.checkpoint.coverage[15].matchCount = 0;
  assert.equal(proposal(a,[]).coverage.countKnown,false);
});

test('a current twelve-league zero cannot be certified', () => {
  const a = input();
  a.checkpoint.fixtures = [];
  a.checkpoint.coverage = a.checkpoint.coverage.slice(0,12);
  assert.equal(proposal(a,[]).coverage.countKnown,false);
});

test('conference market restrictions are enforced without dropping research', () => {
  const a = input();
  const rejected = proposal(a,[]).excluded;
  assert.deepEqual(rejected.map(r => r.tip),['1','X','2']);
  assert.ok(rejected.every(r => /Conference League/.test(r.reason)));
  assert.equal(Object.keys(a.checkpoint.fixtures[0].analysis.markets).length,5);
});
