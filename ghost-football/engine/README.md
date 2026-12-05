# Ghost Football V4

Work vodi istraživanje i donosi ocjenu za pet tržišta. Python prikuplja izvore, čuva dokaze i nastavlja prekinuti dan. Node provjerava prijedloge pomoću izvornog `../core.js`. Instalacija dodatnih paketa nije potrebna. Potrebni su Python 3.10+ na Linuxu, baza vremenskih zona i Node 20+.

## Izvršavanje

Iz direktorija `ghost-football/` pokreni odgovarajuću komandu.

| Komanda | Učinak |
| --- | --- |
| `python engine/ghost.py start` | Prikupi ponudu od 09:00 do 09:00 za svih 12 takmičenja. Sačuvaj svaki obrađeni meč. |
| `python engine/ghost.py resume` | Učitaj postojeći zapis. Prvo obradi nezapočete mečeve, pa dopuni djelimične. |
| `python engine/ghost.py resume --fixture ID --evidence pregled.json` | Unesi analizu tog meča. Dokument je mapa od ID-a do podataka koje prima research.analyze_fixture. Primjeri sa stvarnim izvorima su u analysis-tests/v4-field. |
| `python engine/ghost.py status` | Vrati brojeve iz sačuvanog zapisa i identifikatore datuma u pročitanom produkcijskom stanju. |
| `python engine/ghost.py inspect` | Vrati i greške, posljednji napredak i stanje objave. |
| `python engine/ghost.py validate --review provjera.json` | Primijeni svježu provjeru i ispitaj kombinacije. |
| `python engine/ghost.py publish` | U probnom režimu izvrši simulirani upis i ponovo pročitaj izolovani obračun. |
| `python engine/ghost.py dry-run --date YYYY-MM-DD --offer ponuda.json` | Ponovi obradu dokazive ponude u testnom direktoriju. Sat objave ostaje stvaran. |

Sačuvaj svaki pojedinačni rezultat. Ako kontrolisani proces raspolaže autorizovanim GitHub tokenom, koristi `--github` i token samo iz varijable `GITHUB_TOKEN`. Work sa povezanom GitHub aplikacijom može odraditi isti korak bez tokena u shellu. Na početku učitaj posljednje verzije data.json i testnog zapisa na grani master. Izvrši pripremu lokalno, zatim po svakom meču uporedi početni, lokalni i ponovo učitani udaljeni zapis funkcijom storage.merge_checkpoint, upiši sa očekivanim SHA i potvrdi sadržaj ponovnim čitanjem. Za stvarni upis na GitHub unutar trenutne migracije dozvoljeni su samo izdvojeni testni fajlovi. U slučaju konflikta istog meča, učitaj noviji zapis i ponovi samo potrebnu dopunu. HTTP greška ili nečitljiv sadržaj ne znače da fajl nedostaje.

## Dnevna odluka

Od 09:00 do 13:00 agent koristi zbirnu ponudu, zatim rješava nedostajuće podatke po meču u grupama do četiri. Za pristup koji je izvor odbio, pređi na njegovu javnu stranicu kroz odobrenu integraciju ili drugi objavljeni izvor. Pregledaj kompletne rezultate oba tima, domaću/gostujuću formu, izostanke i mogući sastav. Za H2H, sudiju i naprednu statistiku zabilježi podatak ili stvarni pokušaj i posljedicu po rizik. Za svaki od 1/X/2/3+/GG navedi suprotstavljene argumente, vlastitu procjenu, neizvjesnost i odluku. Svaki izvor ima URL i stvarno vrijeme provjere. Zaključak i model čuvaju se odvojeno. Kad je izbor poznat tek nakon igre, označi retrospektivu i izostavi preporuku.

Za djelimičnu pokrivenost analitičar obrazlaže širinu pregleda. Revidirane cijene iz `provjera.json` moraju poticati od imenovanog bookmakera. Format sadrži `date`, opcionu `coverageDecision` s poljima `sufficient` i `reason`, te `fixtures` kao mapu ID-eva. Svaki unos ima `odds` po tržištima i `publicationReview` sa home, away, league, kickoff, status, checkedAt, source, absencesSources i lineupsSources. Zaključak iz nova dva izvora ili promjena u sastavu traže ponovno razmatranje odabranog tržišta. Za svježu kladioničarsku kotaciju i provjeru vijesti implementacija koristi 15 minuta. Ukupna kvota 2–3 provjerava se prije zaokruživanja. Oba virtuelna tiketa koriste isti bankBasis.

U 13:00 i 14:00 inspektor bilježi ostvareni napredak i mogućnost završetka. Za pojedinačni tiket primjenjuje se raniji od rokova 15:00 i prvi početak minus 60 minuta. Po isteku zabilježi razlog i stanje podataka. Odvojeni GitHub Actions live servis nastavlja da prati produkcijske tikete.

## Migracija i provjera

Konfiguracija je u probnom režimu. Novi Work raspored pokreće probni ciklus svakog sata od 09:00 do 15:00 Europe/Berlin. Testni obračuni idu u analysis-tests/v4/. Produkcijski prelazak zahtijeva potvrdu korisnika, provjeren saldo, deaktiviranje prethodnog izdavača i promjenu režima. U postupku prelaska treba potvrditi stvarni transport upisa i najsvježije javno stanje. Usklađivanje ranijih službenih rezultata i izmjena live servisa imaju zasebno odobrenje.

Izvrši `python -m unittest discover -s engine` i `node --test core.test.js engine/test_tickets.cjs`. Klupski nazivi, provjera svježine, datumi, granice kvota, bankarski obračun, konflikti i oporavak pokriveni su izdvojenim testovima. Za istorijski pregled koristi `python engine/evaluate.py data.json YYYY-MM-DD`. ROI koristi obračunate uloge. Brier koristi samo objavljene provjerljive vjerovatnoće i konačne ishode.
