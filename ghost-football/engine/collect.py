"""Public football schedule, FairXG and prematch bookmaker quote collectors."""
import argparse
import concurrent.futures
import copy
import gzip
import html
import json
import re
import time
import unicodedata
from datetime import date, datetime, time as wall_time, timedelta, timezone
from urllib.error import HTTPError
from urllib.parse import urljoin
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

BERLIN = ZoneInfo('Europe/Berlin')
UTC = timezone.utc
FAIR = 'https://fairxg.com/sport/football'
TIP = 'https://tipsterarea.com'
LIVE = 'https://www.livescore.mobi'
# Display name -> league in ESPN, FairXG, LiveScore path and TipsterArea.
LEAGUES = {
    'Premier League': ('eng.1', 'E0', 'england/premier-league', 'England - Premier League'),
    'Bundesliga': ('ger.1', 'D1', 'germany/bundesliga', 'Germany - Bundesliga'),
    'La Liga': ('esp.1', 'SP1', 'spain/laliga', 'Spain - Primera Division'),
    'Serie A': ('ita.1', 'I1', 'italy/serie-a', 'Italy - Serie A'),
    'Ligue 1': ('fra.1', 'F1', 'france/ligue-1', 'France - Ligue 1'),
    'Primeira Liga': ('por.1', 'P1', 'portugal/primeira-liga', 'Portugal - Primeira Liga'),
    'Eredivisie': ('ned.1', 'N1', 'holland/eredivisie', 'Netherlands - Eredivisie'),
    'Scottish Premiership': ('sco.1', 'SC0', 'scotland/premiership', 'Scotland - Premiership'),
    'Niké liga': ('svk.1', None, 'slovakia/super-liga', 'Slovakia - Superliga'),
    'Ekstraklasa': ('pol.1', 'POL', 'poland/ekstraklasa', 'Poland - Ekstraklasa'),
    'SuperLiga Srbije': ('srb.1', None, 'serbia/super-liga', 'Serbia - SuperLiga'),
    'Belgian Pro League': ('bel.1', 'B1', 'belgium/belgian-pro-league', 'Belgium - Pro League'),
}
LIVE_NAMES = {row[2]: key for key, row in LEAGUES.items()}
LIVE_NAMES.update({'belgium/first-division-a': 'Belgian Pro League', 'belgium/pro-league': 'Belgian Pro League', 'slovakia/nike-liga':'Niké liga', 'serbia/superliga':'SuperLiga Srbije'})
TIP_NAMES = {row[3]: key for key, row in LEAGUES.items()}
TIP_NAMES.update({'Serbia - SuperLiga': 'SuperLiga Srbije', 'Serbia - Super Liga':'SuperLiga Srbije', 'Belgium - First Division A':'Belgian Pro League','Slovakia - Super Liga':'Niké liga','Slovakia - Niké Liga':'Niké liga'})
MARKETS = ('1', 'X', '2', '3+', 'GG')


def clean(value):
    return ' '.join(html.unescape(re.sub('<[^>]+>', ' ', value)).split())


def normal(value):
    value = value.casefold().translate(str.maketrans({'ł':'l','ø':'o','đ':'d','ð':'d','æ':'ae','þ':'th'}))
    return '-'.join(re.findall('[a-z0-9]+', unicodedata.normalize('NFKD', value).encode('ascii', 'ignore').decode()))


# Explicit team aliases only. Suffixes B, II, U21, women etc. are significant.
ALIASES = {
    'sporting-cp': ['Sporting Lisbon','Sp Lisbon','Sporting Clube de Portugal','Sporting CP Lisboa'],
    'bayern-munich': ['Bayern München','FC Bayern München','Bayern Munich'],
    'psg': ['Paris Saint-Germain','Paris Saint Germain','Paris SG'],
    'roma': ['AS Roma'], 'inter-milan':['Internazionale','Inter','FC Internazionale Milano'],
    'manchester-united':['Man United','Man Utd'], 'paderborn':['SC Paderborn 07','Paderborn 07','SC Paderborn'],
    'alaves':['Deportivo Alaves','CD Alaves'], 'espanyol':['Espanol','RCD Espanyol','Espanyol Barcelona'],
    'maritimo':['CS Maritimo','Maritimo Funchal'], 'groningen':['FC Groningen'], 'telstar':['SC Telstar','Telstar Velsen'],
    'famalicao':['FC Famalicão','Famalicão'],'toulouse':['Toulouse FC'], 'bologna':['Bologna FC 1909'], 'wieczysta-krakow':['KS Wieczysta Krakow'],
    'zaglebie-lubin':['Zaglebie','KGHM Zaglebie Lubin'], 'wisla-krakow':['Wisla','Wisla Krakow SA'],
}
# Names confirmed against the paired teams, competition and UTC kickoff on 5 Dec.
# Senior, reserve and age-group names remain separate.
ALIASES.update({
    'racing-santander':['Santander'], 'deportivo-la-coruna':['La Coruna','Deportivo A Coruna','Deportivo'],
    'cracovia':['Cracovia Krakow'], 'como':['Como 1907'], 'augsburg':['FC Augsburg'],
    'fc-koln':['FC Cologne','1. FC Köln'], 'bayer-leverkusen':['Leverkusen'],
    'borussia-monchengladbach':["M'gladbach","Borussia M'gladbach",'Borussia Mönchengladbach'],
    'freiburg':['SC Freiburg'], 'hoffenheim':['TSG Hoffenheim'], 'mainz':['Mainz 05'],
    'union-berlin':['1. FC Union Berlin'], 'hamburger-sv':['Hamburg SV','Hamburg','Hamburger'],
    'bournemouth':['AFC Bournemouth'], 'hull-city':['Hull'], 'leeds-united':['Leeds'],
    'ipswich-town':['Ipswich'], 'coventry-city':['Coventry'], 'st-johnstone':['Saint Johnstone'],
    'dundee':['Dundee FC'], 'crvena-zvezda':['Crvena zvezda Belgrade','FK Crvena Zvezda'],
    'rayo-vallecano':['Vallecano'], 'willem-ii':['Willem II Tilburg'], 'feyenoord':['Feyenoord Rotterdam'],
    'nacional':['C.D. Nacional'], 'auxerre':['AJ Auxerre'], 'eintracht-frankfurt':['Ein Frankfurt'],
    'real-sociedad':['Sociedad'], 'nottingham-forest':["Nott'm Forest",'Nottingham'],
    'brighton':['Brighton & Hove Albion'], 'st-mirren':['Saint Mirren'], 'hearts':['Heart of Midlothian'],
    'nec-nijmegen':['Nijmegen'], 'fc-porto':['Porto'], 'legia-warszawa':['Legia'],
    'monaco':['AS Monaco'], 'le-havre':['Le Havre AC'], 'fortuna-sittard':['For Sittard'],
    'pec-zwolle':['FC Zwolle','Zwolle'], 'celta-vigo':['Celta'], 'manchester-city':['Man City'],
    'braga':['SC Braga','Sp Braga'],
})
ALIAS_KEY = {normal(alias): key for key, aliases in ALIASES.items() for alias in aliases+[key]}


def team_key(name):
    return ALIAS_KEY.get(normal(name), normal(name))


def same_pair(a, b):
    return a['league'] == b['league'] and all(team_key(a[k]) == team_key(b[k]) for k in ('home','away'))


def instant(s):
    v = datetime.fromisoformat(s.replace('Z','+00:00'))
    if v.tzinfo is None:
        raise ValueError('kickoff requires timezone')
    return v


def same_fixture(a,b):
    return same_pair(a,b) and abs((instant(a['kickoff'])-instant(b['kickoff'])).total_seconds()) < 60


def stamp():
    return datetime.now(UTC).isoformat(timespec='seconds')


def fetch(url):
    for attempt in range(2):
        try:
            request = Request(url, headers={'User-Agent':'GhostFootballResearch/4.0','Accept-Encoding':'gzip','Accept':'*/*'})
            with urlopen(request, timeout=9) as r:
                data=r.read(8_000_001)
            if len(data)>8_000_000: raise ValueError('source exceeds response limit')
            if data[:2] == b'\x1f\x8b': data=gzip.decompress(data)
            return data.decode('utf-8-sig')
        except HTTPError as exc:
            if exc.code < 500 or attempt: raise
        except OSError:
            if attempt: raise
        time.sleep(0.3)


def attr(tag, name):
    m=re.search(r'\b'+re.escape(name)+r'="([^"]*)"',tag)
    return html.unescape(m[1]) if m else ''


def pick(regex, content):
    m=re.search(regex,content,re.S)
    return clean(m[1]) if m else ''


def odds_value(value):
    try:
        v=float(value)
        return v if 1<v<10000 else None
    except (ValueError,TypeError): return None


def fair_index(page, url):
    rows=[]
    for tag,body in re.findall(r'(<a\b[^>]*\bclass="mrow\b[^>]*>)(.*?)</a>',page,re.S):
        names=re.findall(r'<span class="name\b[^"]*">([^<]+)</span>',body)
        comp=pick(r'<span class="mrow-comp">([^<]+)',body)
        league=next((k for k,v in LEAGUES.items() if k==comp or (v[1] and attr(tag,'data-comp')==v[1])),None)
        kick=pick(r'data-kickoff="([^"]+)"',body)
        vs=re.findall(r'class="cell-v">([0-9]+)%',body)
        os=re.findall(r'class="cell-o">([^<]+)',body)
        if not (league and len(names)==2 and kick and len(vs)==5 and len(os)==5): continue
        xg=re.fullmatch(r'xG\s+([0-9.]+)',os[3]);link=urljoin(FAIR,attr(tag,'href'))
        rows.append({'league':league,'home':clean(names[0]),'away':clean(names[1]),'kickoff':kick,'fairUrl':link,
                     'fairxg':{'source':url,'checkedAt':stamp(),'probabilities':dict(zip(MARKETS,map(int,vs))),
                               'fairOdds':dict(zip(MARKETS,[odds_value(x) for x in os])), 'xg':float(xg[1]) if xg else None}})
    if not rows: raise ValueError('no recognizable FairXG rows')
    return rows


def tip_index(page, day):
    heading=pick(r'<h1 id="date-nav-title">(.*?)</h1>',page)
    if day.strftime('%A, %-d %B, %Y') not in heading: raise ValueError('TipsterArea date mismatch')
    rows=[]; league=None
    parts=re.finditer(r'<span class="league-name"><span>([^<]+)</span>|(<a class="game[^>]*>)(.*?)</a>',page,re.S)
    for m in parts:
        if m[1]: league=TIP_NAMES.get(clean(m[1])); continue
        if not league: continue
        body=m[3]; clock=pick(r'class="time(?: [^"]*)?">([^<]+)',body)
        home=pick(r'class="home"><span(?: [^>]*)?>(.*?)</span>',body);away=pick(r'class="away"><span(?: [^>]*)?>(.*?)</span>',body)
        if not re.fullmatch(r'\d{1,2}:\d{2}',clock) or not home or not away: raise ValueError('unrecognized schedule row')
        when=datetime.combine(day,wall_time.fromisoformat(clock),UTC)
        state=pick(r'<span class="status ([^" ]+)',body) or ('started' if 'notime started' in body else 'unknown')
        rows.append({'league':league,'home':home,'away':away,'kickoff':when.isoformat(),'matchStatus':state,'tipUrl':urljoin(TIP,attr(m[2],'href'))})
    if 'class="game' not in page or 'class="league-name"' not in page: raise ValueError('unrecognized TipsterArea listing')
    return rows


def live_index(page,day):
    title=pick(r'<title[^>]*>(.*?)</title>',page)
    if day.strftime('%-d %B %Y') not in title: raise ValueError('LiveScore date mismatch')
    rows=[]; parsed=0
    for path,body in re.findall(r'<a href="(/football/[^"?]+/\d+/)(?:\?[^"<>]*)?"[^>]*>(.*?)</a>',page,re.S):
        time_id=re.search(r'data-favouritesDetails="football-(\d+)-(\d{13})"',body,re.I)
        if not time_id: continue
        parsed+=1;league=LIVE_NAMES.get('/'.join(path.strip('/').split('/')[1:3]))
        if not league: continue
        teams=re.findall(r'<span class="Ch">([^<]+)</span>',body)
        if len(teams)!=2: raise ValueError('unrecognized LiveScore teams')
        state=pick(r'<span class="[^"]*Cg[^"]*">(.*?)</span>',body)
        rows.append({'league':league,'home':clean(teams[0]),'away':clean(teams[1]),
                     'kickoff':datetime.fromtimestamp(int(time_id[2])/1000,UTC).isoformat(),
                     'liveUrl':urljoin(LIVE,path),'matchStatus':'scheduled' if re.fullmatch(r'\d{1,2}:\d{2}',state) else state or 'unknown'})
    if not parsed: raise ValueError('unrecognized LiveScore listing')
    return rows


def tip_detail(page, fixture, url, when):
    section=pick(r'<h1 id="title"[^>]*>([^<]+)',page)
    teams=re.findall(r'<h2 itemprop="name">([^<]+)</h2>',page)
    kickoff=pick(r'itemprop="startDate" content="([^"]+)"',page)
    if len(teams)!=2 or not kickoff: raise ValueError('TipsterArea missing identity')
    start=datetime.fromisoformat(kickoff)
    other={'league':TIP_NAMES.get(section),'home':clean(teams[0]),'away':clean(teams[1]),'kickoff':(start if start.tzinfo else start.replace(tzinfo=UTC)).isoformat()}
    if not same_fixture(fixture,other): raise ValueError('TipsterArea fixture identity or kickoff mismatch')
    update=pick(r'accurate at last update\s+(\d{2}\.\d{2}\.\d{4} \d{2}:\d{2})',page)
    updated=(datetime.strptime(update,'%d.%m.%Y %H:%M').replace(tzinfo=UTC).isoformat() if update else None)
    offers={}
    for table in re.findall(r'<table class="odds">(.*?)</table>',page,re.S):
        kind=pick(r'<th class="odds-type"[^>]*>(.*?)</th>',table)
        headers=[clean(x) for x in re.findall(r'<th\b[^>]*>(.*?)</th>',table,re.S)]
        for row in re.findall(r'<tr>(.*?)</tr>',table,re.S):
            book=pick(r'<img[^>]+alt="([^"]+)"',row)
            if not book: continue
            prices=[odds_value(x) for x in re.findall(r'<td class="odd(?: [^"]*)?">([^<]+)</td>',row)]
            choices=[]
            if kind=='Standard 1X2' and headers[1:]==['1','X','2'] and len(prices)==3: choices=zip(MARKETS[:3],prices)
            if kind=='Over/Under' and headers[1:]==['Goals','Under','Over'] and len(prices)==2 and pick(r'<td class="center">([^<]+)',row)=='2.5': choices=[('3+',prices[1])]
            if kind=='BTS' and headers[1:]==['Yes','No'] and len(prices)==2: choices=[('GG',prices[0])]
            for market,price in choices:
                if price and price>offers.get(market,{}).get('value',0):
                    offers[market]={'value':price,'provider':book,'source':url,'checkedAt':when,'sourceUpdatedAt':updated,'type':'bookmaker'}
    return offers


def team_histories(page, fixture, url, when):
    """Read the two all-competition Last Matches tables and the separate H2H sample."""
    evidence = {'history': {}, 'coverage': {}, 'optional': {}}
    tables = re.findall(r'<h2>([^<]+)</h2>\s*</div>\s*<table class="games-stat">(.*?)</table>', page, re.S)
    for title, table in tables:
        h2h = title.strip() == 'Head to Head'
        team = clean(title).removesuffix(' - Last Matches')
        side = next((s for s in ('home','away') if team_key(team)==team_key(fixture[s])), None)
        if not h2h and (not side or not title.endswith(' - Last Matches')):
            continue
        rows=[]; complete=True
        for raw in re.findall(r'<tr[^>]*>(.*?)</tr>', table, re.S):
            cells={classes.split()[0]:clean(value) for classes,value in re.findall(
                r'<td class="([^"]+)"[^>]*>(.*?)</td>',raw,re.S)}
            if not cells: continue
            try:
                played=datetime.strptime(cells['date'],'%d.%m.%Y').date()
                if played >= instant(fixture['kickoff']).astimezone(BERLIN).date(): continue
                comp=cells['tourn']
                if any(x in comp.casefold() for x in ('friendly','friendlies','testspiel','amical')):continue
                score=re.fullmatch(r'(\d+)\s*-\s*(\d+)',cells['result'])
                if not score: raise ValueError('no regulation score')
                h,a=int(score[1]),int(score[2])
                names=[team_key(cells[k]) for k in ('hteam','ateam')]
                if h2h:
                    if sorted(names)!=sorted(team_key(fixture[k]) for k in ('home','away')):raise ValueError('wrong pair')
                    rows.append({'date':played.isoformat(),'home':cells['hteam'],'away':cells['ateam'],
                                 'homeScore':h,'awayScore':a,'competition':comp,'source':url})
                else:
                    match=team_key(fixture[side])
                    if names.count(match)!=1: raise ValueError('wrong team')
                    at_home=names[0]==match
                    rows.append({'date':played.isoformat(),'opponent':cells['ateam' if at_home else 'hteam'],
                                 'venue':'home' if at_home else 'away','gf':h if at_home else a,
                                 'ga':a if at_home else h,'competition':comp,'source':url})
            except (KeyError,ValueError):
                complete=False
        rows.sort(key=lambda x:x['date'],reverse=True)
        if h2h and rows:
            evidence['optional']['h2h']={'source':url,'checkedAt':when,'matches':rows[:5],
                'summary':'Posljednji međusobni rezultati: '+', '.join(
                    f"{r['date']} {r['home']} {r['homeScore']}–{r['awayScore']} {r['away']}" for r in rows[:5])}
        elif side and rows:
            evidence['history'][side]=rows
            evidence['coverage'][side]='all-competitive' if complete and len(rows)>=5 else 'partial'
    return evidence


def fair_detail(page, fx, url, when):
    ev=None
    for snippet in re.findall(r'<script type="application/ld\+json">(.*?)</script>',page,re.S):
        obj=json.loads(snippet)
        if isinstance(obj,dict) and obj.get('@type')=='SportsEvent': ev=obj;break
    if not ev: raise ValueError('FairXG event identity unavailable')
    other={'league':pick(r'<span class="mh-comp">(.*?)</span>',page),'home':ev['homeTeam']['name'],'away':ev['awayTeam']['name'],'kickoff':ev['startDate']}
    if not same_fixture(fx,other): raise ValueError('FairXG detail identity or kickoff mismatch')
    model=copy.deepcopy(fx.get('fairxg',{})); market_odds={}
    row=re.search(r'<tr[^>]*>\s*<th>Best price on offer</th>(.*?)</tr>',page,re.S)
    if row:
        prices=re.findall(r'<td[^>]*>(.*?)</td>',row[1],re.S)
        if len(prices)==3:
            for k,value in zip(MARKETS,prices):
                price=odds_value(clean(value))
                if price: market_odds[k]={'value':price,'provider':'FairXG — best price on offer','type':'bookmaker','source':url,'checkedAt':when}
    if model.get('probabilities'):
        for k,label in [('3+','Over 2.5'),('GG','Both score: yes')]:
            m=re.search(r'<div class="mkt"><span>'+re.escape(label)+r'</span><b>(\d+)%</b><small>([\d.]+)</small>',page)
            if m:
                model['probabilities'][k]=int(m[1]);model['fairOdds'][k]=float(m[2])
        x=re.search(r'<span>Expected goals</span><b>([\d.]+)\s*[–-]\s*([\d.]+)</b>',page)
        if x: model.update({'homeXg':float(x[1]),'awayXg':float(x[2])})
        model.update({'detailSource':url,'detailCheckedAt':when})
    return model,market_odds


def enrich_fixture(fixture, fetcher=fetch):
    fx=copy.deepcopy(fixture);prices={};fx['collectorErrors']=[];fx['kickoffRecheckedAt']=None
    for key in ('fairUrl','tipUrl'):
        url=fx.get(key)
        if not url: continue
        try:
            page=fetcher(url);when=stamp()
            if key=='fairUrl':
                model,quotes=fair_detail(page,fx,url,when)
                if model: fx['fairxg']=model
                fx['aggregatedMarketOdds']=quotes
            else:
                prices.update(tip_detail(page,fx,url,when))
                fx['sourceEvidence']=team_histories(page,fx,url,when)
            fx['kickoffRecheckedAt']=when
        except (OSError,ValueError,TypeError,KeyError) as e: fx['collectorErrors'].append({'source':url,'error':str(e),'checkedAt':stamp()})
    fx['odds']=prices;return fx


def refresh_fixture(fixture,fetcher=fetch):
    """Re-read prematch quotes and event identity, clearing stale quotes on failure."""
    return enrich_fixture(fixture,fetcher)


def espn_rows(page, league, url):
    data=json.loads(page)
    if not isinstance(data.get('events'),list) or not any(x.get('slug')==LEAGUES[league][0] for x in data.get('leagues',[])):
        raise ValueError('unknown ESPN response or competition')
    rows=[]
    for ev in data['events']:
        c=ev['competitions'][0];teams={t['homeAway']:t['team'] for t in c['competitors']}
        rows.append({'league':league,'home':teams['home']['displayName'],'away':teams['away']['displayName'],'kickoff':ev['date'],
                     'espnId':str(ev['id']),'homeId':str(teams['home']['id']),'awayId':str(teams['away']['id']),
                     'matchStatus':ev['status']['type']['state'],'espnUrl':url})
    return rows


def collect_day(day, enrich=True, fetcher=fetch):
    day=date.fromisoformat(day) if isinstance(day,str) else day
    start=datetime.combine(day,wall_time(9),BERLIN);end=datetime.combine(day+timedelta(days=1),wall_time(9),BERLIN)
    jobs=[]
    for d in (day,day+timedelta(days=1)):
        jobs.extend([('live',d,f'{LIVE}/football/{d.isoformat()}/?tz=0'),('tip',d,f'{TIP}/matches/date-{d:%d-%m-%Y}')])
    jobs.append(('fair',None,FAIR))
    for report_day in (day, day+timedelta(days=1)):
        jobs.extend(('espn',(league, report_day),f'https://site.api.espn.com/apis/site/v2/sports/soccer/{row[0]}/scoreboard?dates={report_day:%Y%m%d}') for league,row in LEAGUES.items())
    fixtures=[];sources=[];errors=[];valid={'live':set(),'tip':set(),'espn':set()}; discrepancies=set()
    def run(job):
        kind,which,url=job
        try:
            data=fetcher(url)
            if kind=='live': rows=live_index(data,which)
            elif kind=='tip': rows=tip_index(data,which)
            elif kind=='espn': rows=espn_rows(data,which[0],url)
            else: rows=fair_index(data,url)
            return [r for r in rows if start<=instant(r['kickoff'])<end],None
        except (ValueError,OSError,KeyError,TypeError,IndexError) as e: return [],str(e)
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        results=list(pool.map(run,jobs))
    for (provider,key,url),(rows,err) in zip(jobs,results):
        checked=stamp();sources.append({'provider':provider,'url':url,'checkedAt':checked,'error':err})
        if err: errors.append({'source':url,'error':err});continue
        if provider in valid: valid[provider].add(key)
        for row in rows:
            matches=[x for x in fixtures if same_pair(x,row)]
            if matches:
                fx=matches[0]
                if not same_fixture(fx,row):
                    discrepancies.add(fx['league']);fx['ineligibleForPublication']=True
                    fx.setdefault('scheduleConflicts',[]).append({'source':url,'kickoff':row['kickoff']});continue
                fx.update({k:v for k,v in row.items() if k not in ('home','away','league','kickoff','matchStatus')})
                if row.get('matchStatus','scheduled').lower() not in ('scheduled','pre','unknown',''): fx['matchStatus']=row['matchStatus']
            else:
                fx={**row,'id':f"{instant(row['kickoff']).astimezone(BERLIN):%Y-%m-%d}-{team_key(row['home'])}-{team_key(row['away'])}",
                    'scheduleSource':url,'leagueCode':LEAGUES[row['league']][0],'status':'pending','attempts':0,'analysis':{},'odds':{},'espnId':row.get('espnId'),
                    'ineligibleForPublication':False,'sources':[],'missing':[]};fixtures.append(fx)
            if provider=='espn' and matches and all(str(row.get(k) or '').isdigit() for k in ('espnId','homeId','awayId')):
                fx['espn']={'verified':True,'league':LEAGUES[row['league']][0], 'eventId':row['espnId'], 'homeId':row['homeId'], 'awayId':row['awayId']}
            fx['sources'].append({'provider':provider,'url':url,'checkedAt':checked})
            if fx.get('matchStatus','unknown').lower() not in ('pre','scheduled','unknown','') or instant(fx['kickoff']) < datetime.now(UTC)+timedelta(hours=1): fx['ineligibleForPublication']=True
    # Ambiguous aliases or conflicting reported starts cannot feed a ticket.
    for fx in fixtures:
        for other in fixtures:
            if fx is other or fx['league']!=other['league'] or instant(fx['kickoff'])!=instant(other['kickoff']): continue
            if any(team_key(fx[x])==team_key(other[x]) for x in ('home','away')):
                discrepancies.add(fx['league']);fx['ineligibleForPublication']=True
    for fx in fixtures:
        if not fx.get('fairxg') and LEAGUES[fx['league']][1]:
            league_url=FAIR+'?competition='+LEAGUES[fx['league']][1]
            # Keep failures explicit; the independent research module can supply a documented fallback.
            if not any(s['url']==league_url for s in sources):
                try:
                    rs=fair_index(fetcher(league_url),league_url)
                    for target in fixtures:
                        hit=next((x for x in rs if same_fixture(target,x)),None)
                        if hit: target.update({k:hit[k] for k in ('fairxg','fairUrl')})
                    error=None
                except (ValueError,OSError) as exc: error=str(exc);errors.append({'source':league_url,'error':error})
                sources.append({'provider':'fair','url':league_url,'checkedAt':stamp(),'error':error})
    if enrich:
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool: fixtures=list(pool.map(lambda f:enrich_fixture(f,fetcher),fixtures))
    coverage=[]
    for league in LEAGUES:
        records=[f for f in fixtures if f['league']==league];n=len(records)
        broad=len(valid['live'])==2 and len(valid['tip'])==2
        verified=all((league, d) in valid['espn'] for d in (day,day+timedelta(days=1))) or broad
        status=('unavailable' if league in discrepancies else 'covered' if n and verified else 'no_matches' if not n and verified else 'unavailable')
        urls=[s['url'] for s in sources if not s['error'] and (s['provider'] in ('live','tip') or s['provider']=='espn' and '/'+LEAGUES[league][0]+'/' in s['url'])]
        if not urls: urls=[s['url'] for s in sources if s['provider'] in ('live','tip')]
        coverage.append({'league':league,'status':status,'matchCount':None if status=='unavailable' else n,'observedMatches':n,'source':urls[0], 'sources':urls,'checkedAt':stamp()})
    return {'version':4,'date':day.isoformat(),'timezone':'Europe/Berlin','mode':'dry-run','coverage':coverage,'fixtures':sorted(fixtures,key=lambda x:(x['kickoff'],x['league'],x['id'])), 'collectionSources':sources,'collectorErrors':errors,'updatedAt':stamp()}


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__);parser.add_argument('day',type=date.fromisoformat);parser.add_argument('--schedule-only',action='store_true');args=parser.parse_args()
    print(json.dumps(collect_day(args.day,enrich=not args.schedule_only),ensure_ascii=False,indent=2))
