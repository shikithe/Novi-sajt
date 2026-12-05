"""Contracts at boundaries where fixture mixups and mislabeled odds affect tickets."""
import json
import unittest
from datetime import date

import collect


class CollectorTest(unittest.TestCase):
    def setUp(self):
        self.fixture = {'league': 'Serie A', 'home': 'Bologna', 'away': 'AS Roma',
                        'kickoff': '2026-12-04T20:45:00+01:00'}
        self.identity = ( '<h1 id="title" itemprop="name">Italy - Serie A <span>(2026)</span></h1>'
                          '<div itemprop="startDate" content="2026-12-04T19:45"></div>'
                          '<h2 itemprop="name">Bologna</h2><h2 itemprop="name">Roma</h2>')

    def test_context_and_senior_team_match(self):
        fx = self.fixture
        self.assertTrue(collect.same_fixture(fx, dict(fx, away='Roma', kickoff='2026-12-04T19:45:00Z')))
        self.assertFalse(collect.same_fixture(fx, dict(fx, away='Roma U21')))
        self.assertFalse(collect.same_fixture(fx, dict(fx, away='Roma B')))
        self.assertFalse(collect.same_fixture(fx, dict(fx, league='Coppa Italia')))
        self.assertFalse(collect.same_fixture(fx, dict(fx, kickoff='2026-12-05T19:45:00Z')))
        self.assertEqual(collect.team_key('FC Famalicão'), collect.team_key('Famalicao'))
        self.assertNotEqual(collect.team_key('FC Famalicão II'), collect.team_key('Famalicao'))

    @staticmethod
    def quote_table(kind, headers, rows):
        head = ''.join('<th>'+h+'</th>' for h in headers)
        body = ''.join('<tr><td class="bookmaker"><img alt="'+book+'"/></td>'
                       + ''.join('<td class="'+cl+'">'+str(value)+'</td>' for cl,value in cells)
                       + '</tr>' for book,cells in rows)
        return '<table class="odds"><tr><th class="odds-type">'+kind+'</th>'+head+'</tr>'+body+'</table>'

    def test_market_columns_and_named_books(self):
        page = self.identity + self.quote_table('Standard 1X2', ['1','X','2'],
                     [('One',[('odd','1.6'),('odd','3.1'),('odd','4.5')]),
                      ('Two',[('odd','1.5'),('odd','3.4'),('odd','4.1')])])
        page += self.quote_table('Over/Under', ['Goals','Under','Over'],
                     [('Two',[('center','2.5'),('odd','1.9'),('odd','1.85')]),
                      ('One',[('center','3.5'),('odd','1.4'),('odd','3.7')])])
        page += self.quote_table('BTS',['Yes','No'], [('Two',[('center','&nbsp;'),('odd','1.74'),('odd','2.1')])])
        quotes=collect.tip_detail(page,self.fixture,'https://tipsterarea.com/match/test','2026-12-04T12:00:00Z')
        self.assertEqual({k:(v['value'],v['provider']) for k,v in quotes.items()},
                         {'1':(1.6,'One'),'X':(3.4,'Two'),'2':(4.5,'One'),'3+':(1.85,'Two'),'GG':(1.74,'Two')})
        with self.assertRaises(ValueError):
            collect.tip_detail(page,dict(self.fixture,away='Roma U21'),'https://tipsterarea.com/','2026-12-04T12:00:00Z')

    def test_stale_odds_cleared_and_anonymous_quotes_separate(self):
        event={'@type':'SportsEvent','homeTeam':{'name':'Bologna'},'awayTeam':{'name':'Roma'},'startDate':self.fixture['kickoff']}
        page='<script type="application/ld+json">'+json.dumps(event)+'</script><span class="mh-comp">Serie A</span>'
        page+='<tr><th>Best price on offer</th><td>1.60</td><td>3.4</td><td>4.5</td></tr>'
        row=dict(self.fixture, fairUrl='https://fairxg.com/test',odds={'X':{'value':3.2}})
        self.assertFalse(collect.refresh_fixture(row,lambda _:page)['odds'])
        result=collect.refresh_fixture(row,lambda _:page.replace('Bologna','Roma'))
        self.assertIsNone(result['kickoffRecheckedAt'])
        self.assertTrue(result['collectorErrors'])
        self.assertEqual(row['odds']['X']['value'],3.2)

    def test_unavailable_is_not_zero_fixtures(self):
        def no_data(url):
            raise OSError('offline')
        day=collect.collect_day(date(2026,12,4),False,no_data)
        self.assertEqual(len(day['coverage']),12)
        self.assertTrue(all(x['status']=='unavailable' and x['matchCount'] is None for x in day['coverage']))

    def test_empty_unknown_espn_league_is_not_coverage(self):
        with self.assertRaises(ValueError):
            collect.espn_rows('{"events":[],"leagues":[]}', 'Serie A', 'https://example.org')


if __name__=='__main__':
    unittest.main()
