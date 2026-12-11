'use strict';

const assert = require('node:assert/strict');
const {createHash} = require('node:crypto');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const Ghost = require('../../core.js');
const live = require('../../live.js');
const replay = require('./settlement-2026-12-10-replay.json');

test('verified final results settle both December 10 virtual tickets in memory', () => {
  const input = readFileSync(join(__dirname, replay.ledger));
  const stored = createHash('sha1').update(`blob ${input.length}\0`).update(input).digest('hex');
  assert.equal(stored, replay.ledgerBlobSha);
  const data = JSON.parse(input);
  const tickets = data.tickets.filter(t => t.date === replay.date);
  assert.equal(tickets.length, 2);
  assert.equal(Ghost.totals(data, replay.date).reserved, 817.77);

  const liveRejections = [];
  for (const fact of replay.evidence) {
    const ticket = tickets.find(t => t.id === fact.ticketId);
    const index = ticket.legs.findIndex(l => l.fixtureId === fact.fixtureId);
    assert.ok(index >= 0, fact.fixtureId);
    const leg = ticket.legs[index];

    // Keep the exact existing labels in the ledger. Scope verified provider
    // spellings to mapping this particular fixture in the isolated replay.
    const aliases = fact.fixtureId === '2026-12-10-st-truiden-ajax'
      ? {home: 'Sint-Truidense', away: 'Ajax Amsterdam'} : {};
    try {
      assert.equal(live.leagueFor(leg), fact.league);
    } catch (error) {
      assert.match(error.message, /^Unsupported league /);
      liveRejections.push(leg.league);
    }
    const espn = live.resolveMapping({...leg, ...aliases}, [fact.event], fact.league);
    assert.equal(espn.eventId, fact.event.id);
    const next = live.apply({...leg, espn}, fact.event, fact.checkedAt);
    assert.equal(next.status, 'final');
    assert.deepEqual([next.homeScore, next.awayScore], fact.officialScore);
    assert.equal(next.endedAtBasis, 'first-confirmed-observation');
    ticket.legs[index] = next;
  }
  for (const ticket of tickets) {
    const {state, payout} = Ghost.calc(ticket);
    assert.equal(state, 'lost');
    assert.equal(payout, 0);
    assert.ok(Ghost.archiveAt(ticket));
  }
  const after = Ghost.totals(data, replay.date);
  assert.deepEqual({bank: after.bank, available: after.available, reserved: after.reserved},
    {bank: 7359.97, available: 7359.97, reserved: 0});
  assert.deepEqual(readFileSync(join(__dirname, replay.ledger)), input);
  console.log('Production live allowlist rejected', [...new Set(liveRejections)].join(', '));
});
