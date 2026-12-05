'use strict';

// Pure proposal builder. Its caller owns durable writes and repeats preflight on each retry.
const Ghost = require('../core.js');
const fs = require('node:fs');
const path = require('node:path');
const markets = ['1', 'X', '2', '3+', 'GG'];
const types = ['Fixevi', 'Golovi'];
const minute = 60_000;
const localClock = new Intl.DateTimeFormat('en-GB', {
  timeZone: 'Europe/Berlin', hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
  second: '2-digit',
});
const text = value => typeof value === 'string' && value.trim().length > 0;
const reasons = value => Array.isArray(value) && value.length > 0 && value.every(text);
const url = value => {
  try { return text(value) && ['http:', 'https:'].includes(new URL(value).protocol); }
  catch { return false; }
};
const urls = value => Array.isArray(value) && value.length > 0 && value.every(url);
const norm = value => String(value ?? '').normalize('NFKD').replace(/\p{M}/gu, '')
  .toLowerCase().replace(/[^\p{L}\p{N}]+/gu, ' ').trim();
const stamp = value => typeof value === 'string' && /(?:Z|[+-]\d\d:\d\d)$/i.test(value)
  ? Date.parse(value) : NaN;
const prob = value => Number.isFinite(value) && value >= 0 && value <= 1;
const fixtureKey = f => [norm(f.home), norm(f.away), stamp(f.kickoff)].join('|');
const sameFixture = (a,b) => fixtureKey(a) === fixtureKey(b)
  || Boolean((a.fixtureId || a.id) && (a.fixtureId || a.id) === (b.fixtureId || b.id))
  || Boolean(a.espn?.eventId && a.espn.league === b.espn?.league && a.espn.eventId === b.espn?.eventId);
const fresh = (at, now, maxAge) => Number.isFinite(stamp(at)) && stamp(at) <= now && now-stamp(at) <= maxAge;

function assertLedger(data, date) {
  if (data?.initialBank !== 10000 || !Array.isArray(data.tickets)) throw Error('Unverified virtual ledger');
  const ids = new Set();
  for (const ticket of data.tickets) {
    if (!text(ticket.id) || ids.has(ticket.id) || !Array.isArray(ticket.legs) || !ticket.legs.length)
      throw Error('Invalid ticket history');
    ids.add(ticket.id);
    if (!Number.isFinite(ticket.stake) || ticket.stake <= 0 || ticket.stake !== Ghost.stakeFor(ticket))
      throw Error('Unverifiable historical stake: ' + ticket.id);
    for (const leg of ticket.legs) {
      if (!Number.isFinite(leg.odds) || leg.odds <= 0) throw Error('Unverifiable historical odds');
      if (leg.status === 'final' && ![leg.homeScore,leg.awayScore].every(v => Number.isInteger(v) && v >= 0))
        throw Error('Unverifiable final score: ' + ticket.id);
    }
  }
  const totals = Ghost.totals(data, date);
  if (!Object.values(totals).every(Number.isFinite) || totals.available < 0 || totals.reserved < 0)
    throw Error('Invalid virtual balance');
  return totals;
}

// Read reviewed, durable official-result observations. Only an explicitly matched
// ticket/leg is compared. A future fixture or an ordinary open stake is unaffected.
function ledgerConflicts(data, observations, now) {
  if (!Array.isArray(observations)) throw Error('Invalid official result register');
  const findings=[];
  const latest=new Map();
  for (const r of observations) {
    if (!r || !text(r.ticketId) || !text(r.home) || !text(r.away) || !Number.isFinite(stamp(r.kickoff)) ||
        !url(r.source) || !Number.isFinite(stamp(r.checkedAt)) || !['final','void'].includes(r.status) ||
        (r.status==='final' && ![r.homeScore,r.awayScore].every(v=>Number.isInteger(v)&&v>=0)))
      throw Error('Invalid verification record in official result register');
    if (stamp(r.checkedAt)>now) continue;
    const key=r.ticketId+'|'+fixtureKey(r);
    if (!latest.has(key) || stamp(r.checkedAt)>stamp(latest.get(key).checkedAt)) latest.set(key,r);
  }
  for (const official of latest.values()) {
    const ticket=data.tickets.find(t=>t.id===official.ticketId);
    if (!ticket) continue;
    const leg=ticket.legs.find(l=>fixtureKey(l)===fixtureKey(official));
    if (!leg) continue;
    if (leg.status===official.status && (official.status==='void' ||
        (leg.homeScore===official.homeScore && leg.awayScore===official.awayScore))) continue;
    findings.push({ticketId:ticket.id, home:leg.home,away:leg.away,kickoff:leg.kickoff,
      recorded:{status:leg.status,homeScore:leg.homeScore,awayScore:leg.awayScore},
      official:{status:official.status,homeScore:official.homeScore,awayScore:official.awayScore},
      source:official.source,checkedAt:official.checkedAt});
  }
  return findings;
}

function clockBlock(cp, now) {
  if (Ghost.dateKey(now) !== cp.date) return 'Checkpoint date differs from Berlin publication date';
  const [h,m,s] = localClock.format(now).split(':').map(Number);
  if (h < 9 || h > 15 || (h === 15 && (m || s || now % 1000))) return 'Outside 09:00–15:00 Europe/Berlin';
  for (const hour of [13,14]) {
    if (h < hour || (h === hour && !m && !s && !(now % 1000))) continue;
    const granted = cp.publication?.extensions?.some(e => {
      const t = stamp(e.at);
      return e.hour === hour && text(e.reason) && Number.isFinite(t) && t <= now &&
        Ghost.dateKey(t) === cp.date && Number(localClock.format(t).slice(0,2)) === hour;
    });
    if (!granted) return 'Inspector extension missing for ' + hour + ':00';
  }
  return null;
}

function coverageInfo(cp) {
  const count = cp.fixtures.length;
  const complete = cp.fixtures.filter(f => f.status === 'complete').length;
  const rows = Array.isArray(cp.coverage) ? cp.coverage : Object.values(cp.coverage || {});
  const countKnown = rows.length === 12 && rows.every(r => ['covered','no_matches'].includes(r.status))
    && rows.every(r => Number.isInteger(r.matchCount ?? r.count) && (r.matchCount ?? r.count) >= 0)
    && rows.reduce((a,r) => a+(r.matchCount ?? r.count),0) === count;
  if (countKnown && count === complete) return {note:'', block:null, complete,count,countKnown};
  const note = 'Nepotpuna pokrivenost: ' + complete + '/' + count + ' utakmica.' +
    (countKnown ? '' : ' Konačan broj utakmica nije potvrđen.');
  const decision = cp.publication?.coverageDecision;
  const block = decision?.sufficient && text(decision.reason) ? null : 'Partial coverage requires a reasoned breadth decision';
  return {note, block, complete,count,countKnown};
}

function reviewBlock(f, now, maxAge) {
  const r = f.publicationReview;
  if (!r || !fresh(r.checkedAt,now,maxAge) || !url(r.source) || !urls(r.absencesSources) ||
      !urls(r.lineupsSources)) return 'Identity, availability and lineup recheck missing or stale';
  if (!['scheduled','pre'].includes(r.status) || norm(r.home) !== norm(f.home) ||
      norm(r.away) !== norm(f.away) || norm(r.league) !== norm(f.league) ||
      stamp(r.kickoff) !== stamp(f.kickoff)) return 'Fixture differs from its pre-publication recheck';
  return null;
}

function researchBlock(f) {
  const a = f.analysis;
  if (f.status !== 'complete' || !a || !text(a.comment)) return 'Analysis incomplete';
  for (const side of ['home','away']) {
    if (a.lastFive?.[side]?.length !== 5 || !a.venue?.[side] || !a.absences?.[side])
      return 'Missing dated results, venue sample or absence research';
  }
  if (!markets.every(tip => {
    const entry = a.markets?.[tip];
    return entry && prob(entry.modelProbability) && prob(entry.probability) &&
      reasons(entry.for) && reasons(entry.against) && text(entry.uncertainty);
  })) return 'Missing five-market evidence';
  return null;
}

function legCandidate(f, tip, now, note, maxAge, rankOnly) {
  const q = f.odds?.[tip], a = f.analysis.markets[tip];
  if (a.selected !== true || !text(a.rationale)) return {error:'Market lacks analyst endorsement'};
  if (!q || q.type !== 'bookmaker' || !Number.isFinite(q.value) || q.value <= 1 || !url(q.source) ||
      !text(q.provider) || !Number.isFinite(stamp(q.checkedAt)) || stamp(q.checkedAt)>now)
    return {error:'Missing verified bookmaker price'};
  if (!rankOnly && !fresh(q.checkedAt,now,maxAge)) return {error:'Bookmaker price needs refreshing'};
  if (q.value > 2) return {error:'Individual price exceeds selection range'};
  const probability = a.probability;
  const leg = {
    fixtureId:f.id,home:f.home,away:f.away,league:f.league,kickoff:f.kickoff,tip,odds:q.value,
    bookmaker:q.provider,oddsSource:q.source,oddsVerifiedAt:q.checkedAt,
    modelProbability:a.modelProbability,modelProvider:a.modelProvider,modelSource:a.modelSource ?? null,
    modelCheckedAt:a.modelCheckedAt,analystProbability:probability,uncertainty:a.uncertainty,
    analysis:[f.analysis.comment,a.rationale,note].filter(Boolean).join(' '),
    status:'scheduled',homeScore:null,awayScore:null,espn:null,
    updatedAt:new Date(now).toISOString(),
  };
  if (!leg.modelSource && f.analysis.ownModel?.provider===a.modelProvider) {
    leg.modelInputs = f.analysis.ownModel.inputs;
  }
  // live.js requires all three identifiers and the scoreboard league to verify a mapping.
  if (f.espn?.verified === true && ['league','eventId','homeId','awayId'].every(k => text(f.espn[k]))) {
    const {league,eventId,homeId,awayId} = f.espn;
    leg.espn = {league,eventId,homeId,awayId};
  }
  if (!rankOnly) leg.publicationReview = f.publicationReview;
  return {leg,probability,ev:probability*q.value-1};
}

// Exact decimal comparison at the two boundaries. 1.6 × 1.25 must qualify as 2.
function withinRange(a,b) {
  const [aa,bb] = [a,b].map(n => {
    const [whole,fraction=''] = String(n).split('.');
    return [BigInt(whole+fraction),10n**BigInt(fraction.length)];
  });
  const product=aa[0]*bb[0], scale=aa[1]*bb[1];
  return product>=2n*scale && product<=3n*scale;
}

function pairOrder(a,b) {
  return b.probability-a.probability || b.ev-a.ev || a.offBand-b.offBand ||
    a.key.localeCompare(b.key);
}

function pairsFor(legs,type) {
  const candidates = type==='Golovi' ? legs.filter(x=>x.leg.tip==='3+') : legs;
  const pairs=[];
  for (let i=0; i<candidates.length; i++) {
    for (let j=i+1; j<candidates.length; j++) {
      const a=candidates[i], b=candidates[j];
      if (sameFixture(a.leg,b.leg) || !withinRange(a.leg.odds,b.leg.odds)) continue;
      const odds=a.leg.odds*b.leg.odds, probability=a.probability*b.probability;
      const legs=[a.leg,b.leg];
      pairs.push({type,legs,probability,odds,ev:probability*odds-1,
        offBand:legs.filter(l=>l.odds<1.4||l.odds>1.75).length,
        key:legs.map(l=>l.fixtureId+'|'+l.tip).sort().join('/')});
    }
  }
  return pairs.sort(pairOrder);
}

function overlap(pair, legs) {
  return pair.legs.filter(l=>legs.some(e=>sameFixture(l,e))).length;
}
function repeatsMarket(pair, legs) {
  return pair.legs.some(l=>legs.some(e=>sameFixture(l,e)&&l.tip===e.tip));
}
function select(fixevi,golovi,existingLegs) {
  if (!fixevi.length || !golovi.length) {
    const possible=[...fixevi,...golovi];
    possible.sort((a,b)=>overlap(a,existingLegs)-overlap(b,existingLegs) || pairOrder(a,b));
    return possible.slice(0,1);
  }
  let best=null, bestOverlap=Infinity, bestProbability=-1;
  for (const f of fixevi) {
    // Golovi is probability-sorted; when one disjoint partner is found, the
    // remaining partners cannot improve this fixed Fixevi pair.
    for (const g of golovi) {
      if (repeatsMarket(g,f.legs)) continue;
      const shared=overlap(g,f.legs), score=f.probability*g.probability;
      if (shared<bestOverlap || (shared===bestOverlap && score>bestProbability)) {
        best=[f,g]; bestOverlap=shared; bestProbability=score;
      }
      if (shared===0) break;
    }
  }
  if (best) return best;
  // When the same two over markets are the only choices, preserve Golovi's
  // specialty and leave Fixevi available for a later independent publication.
  return [pairOrder(fixevi[0],golovi[0])<0 ? fixevi[0] : golovi[0]];
}

function proposal({data,checkpoint:cp,now:time=new Date().toISOString(),phase='dry-run',names=types,
                   freshMinutes=15},officialResults) {
  if (!cp || !Array.isArray(cp.fixtures) || !/^\d{4}-\d{2}-\d{2}$/.test(cp.date))
    throw Error('Invalid checkpoint');
  if (!['publish','dry-run','rank'].includes(phase)) throw Error('Invalid phase');
  if (phase==='publish' && cp.mode!=='production') throw Error('Production requires a production checkpoint');
  if (!Array.isArray(names)||!names.length||!names.every(n=>types.includes(n))) throw Error('Invalid ticket names');
  const now=typeof time==='number'?time:stamp(time);
  if (!Number.isFinite(now)||!Number.isFinite(freshMinutes)||freshMinutes<=0) throw Error('Invalid clock or freshness');
  const rankOnly=phase==='rank';
  const bankBefore=assertLedger(data,cp.date);
  const observations=officialResults ?? JSON.parse(fs.readFileSync(path.join(__dirname,'official-results.json'),'utf8'));
  const conflicts=ledgerConflicts(data,observations,now);
  const basis=Ghost.dailyPlan(data,cp.date);
  const existing=data.tickets.filter(t=>t.date===cp.date);
  const existingLegs=existing.flatMap(t=>t.legs);
  const coverage=coverageInfo(cp),issues=[], candidates=[],excluded=[];
  if (phase==='publish' && conflicts.length)
    issues.push('Official final result differs from ledger. Reconcile verified results before reserving virtual stakes.');
  if (!rankOnly) {
    const timing=clockBlock(cp,now);
    if (timing) issues.push(timing);
    if (coverage.block) issues.push(coverage.block);
  }
  const maxAge=freshMinutes*minute;
  const fixtureIds=new Set();
  for (const f of cp.fixtures) {
    if (!text(f.id) || fixtureIds.has(f.id)) throw Error('Missing or duplicated checkpoint fixture ID');
    fixtureIds.add(f.id);
    let problem=researchBlock(f);
    if (!problem && (!text(f.home)||!text(f.away)||!text(f.league)||!Number.isFinite(stamp(f.kickoff)) ||
         f.ineligibleForPublication || stamp(f.kickoff)<now+60*minute ||
         (f.matchStatus && !['scheduled','pre'].includes(f.matchStatus))))
      problem='Fixture ineligible, unconfirmed or less than 60 minutes to kickoff';
    if (!problem) {
      const kickoff=stamp(f.kickoff), next=new Date(cp.date+'T12:00:00Z');
      next.setUTCDate(next.getUTCDate()+1);
      const day=Ghost.dateKey(kickoff), hour=Number(localClock.format(kickoff).slice(0,2));
      if (!((day===cp.date && hour>=9)||(day===Ghost.dateKey(next) && hour<9)))
        problem='Fixture outside 09:00-to-09:00 daily offer';
    }
    if (!problem && !rankOnly) problem=reviewBlock(f,now,maxAge);
    if (problem) { excluded.push({fixture:f.id,reason:problem}); continue; }
    for (const tip of markets) {
      if (f.analysis.markets[tip].selected !== true) continue;
      const entry=legCandidate(f,tip,now,coverage.note,maxAge,rankOnly);
      if (entry.error) { excluded.push({fixture:f.id,tip,reason:entry.error}); continue; }
      if (!existingLegs.some(l=>sameFixture(l,entry.leg) && l.tip===tip)) candidates.push(entry);
    }
  }
  const pairs={};
  for (const type of types) {
    const missing=names.includes(type) && !existing.some(t=>t.name===type);
    pairs[type]=missing && basis[type]>0 && basis[type]<=bankBefore.available ? pairsFor(candidates,type):[];
  }
  const selected=select(pairs.Fixevi,pairs.Golovi,existingLegs);
  let chosen=selected;
  if (selected.length===2 && Ghost.cents(basis.Fixevi+basis.Golovi)>bankBefore.available)
    chosen=[...selected].sort(pairOrder).slice(0,1);
  let tickets=[];
  if (!rankOnly && !issues.length) tickets=chosen.map(s=>({
    id:cp.date+'-'+s.type.toLowerCase(),date:cp.date,name:s.type,publishedAt:new Date(now).toISOString(),
    bankBasis:basis.bankBasis,stake:basis[s.type],legs:s.legs,
  }));
  const validation=tickets.length ? Ghost.validatePublication(data,tickets,cp.date,now):null;
  const bankAfter=validation ? Ghost.totals({...data,tickets:[...data.tickets,...tickets]},cp.date):bankBefore;
  if (validation && (validation.availableAfter!==bankAfter.available ||
      Ghost.cents(bankAfter.reserved-bankBefore.reserved)!==validation.debit ||
      tickets.some(t=>Ghost.stakeFor(t)!==t.stake))) throw Error('Reservation simulation disagrees with core');
  const summary=p=>({type:p.type,choices:p.legs.map(l=>({fixture:l.fixtureId,tip:l.tip})),
    probability:p.probability,odds:p.odds,ev:p.ev});
  return {phase,tickets,validation,bankBefore,bankAfter,coverage,issues,excluded,ledgerConflicts:conflicts,
    financialHold:conflicts.length>0,
    ledgerNotice:conflicts.length ? 'Službeni rezultat se razlikuje od evidencije. Obračun je privremen do usklađivanja.' : null,
    ranked:chosen.map(summary),alternatives:Object.fromEntries(types.map(type=>[type,
      pairs[type].filter(p=>!chosen.includes(p)).slice(0,5).map(summary)])),
    combinations:Object.fromEntries(types.map(type=>[type,pairs[type].length])),
    probabilityAssumption:'Procjena tiketa množi subjektivne vjerovatnoće uz pretpostavku nezavisnosti. Zajednički faktori mogu promijeniti rezultat.'};
}

module.exports={proposal,ledgerConflicts};
if (require.main===module) {
  try {
    const input=JSON.parse(require('node:fs').readFileSync(0,'utf8'));
    process.stdout.write(JSON.stringify(proposal(input))+'\n');
  } catch (error) {
    process.stderr.write(error.message+'\n'); process.exitCode=1;
  }
}
