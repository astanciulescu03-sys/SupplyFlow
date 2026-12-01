# CLAUDE.md: Flux de aprovizionare

## Contextul și cerințele
O firmă are un depozit și trei echipe fără sistem comun: Achiziții (comandă pe email, urmăresc în Excel), Depozit (numără marfa pe hârtie) și Contabilitate (primește facturi și nu știe ce a sosit).
Probleme: se plătesc facturi pentru marfă nesosită, se ratează facturi greșite, stocul nu e cunoscut, întârzierile se observă târziu. Marfa poate veni parțial, în tranșe sau necomandată.

Aplicație web internă. Cerințe obligatorii:
1. Fiecare echipă are contul ei și vede doar ce o privește. Orice acțiune poate fi urmărită (cine, ce, când).
2. Emailuri periodice către persoanele care trebuie să afle ce întârzie și ce e blocat.
3. Facturi în RON sau EUR, convertite la cursul din ziua facturii, luat automat dintr-o sursă publică.
4. Livrare într-un repository Git.

## Stack
- Python, Flask (application factory + blueprints), Jinja2 + Bootstrap
- MySQL 8.4 (InnoDB, utf8mb4), SQLAlchemy prin Flask-SQLAlchemy, Flask-Migrate, PyMySQL, cryptography
- Flask-Login, Flask-WTF (CSRF), hash de parole din Werkzeug
- Configurare din `.env` (python-dotenv), requests pentru BNR, defusedxml pentru XML
- pytest
- Windows, cu MySQL instalat local. Fără Docker: nu crea Dockerfile sau fișiere Docker Compose.

## Reguli de cod
- Logica de business stă în `app/services/`. Rutele validează, verifică drepturile și apelează servicii.
- Bani: `Numeric(12,2)`. Cantități: `Numeric(12,3)`. Curs: `Numeric(12,4)`. Doar `Decimal`, niciodată `float`. Rotunjire `ROUND_HALF_UP` la 2 zecimale.
- Timpii se salvează în UTC și se afișează în Europe/Bucharest. "Azi" pentru facturi și întârzieri se calculează în Europe/Bucharest.
- Drepturile se verifică pe server la fiecare rută. Depozitul nu primește prețuri în HTML sau în orice alt răspuns.
- Fiecare modificare de date scrie în jurnalul de audit în aceeași tranzacție. Jurnalul nu se editează și nu se șterge din aplicație.
- Documentele nu se șterg, se anulează.
- Recepțiile, reverificarea și aprobarea facturilor blochează rândurile implicate (`SELECT ... FOR UPDATE`, în ordine fixă), ca două cereri simultane să nu plătească aceeași marfă. Atenție la izolarea implicită `REPEATABLE READ` din MySQL: cantitățile se citesc după blocare, cu date actuale.
- Schimbările de schemă se fac doar prin migrări.
- Fără secrete în cod sau în Git. `.env` este în `.gitignore`, iar `.env.example` are valori fictive.
- Identificatorii din cod sunt în engleză. Interfața, emailurile și README sunt în română.

## Roluri
| Rol | Poate | Vede |
|---|---|---|
| purchasing | furnizori, produse, comenzi, închidere linii, decizii pentru marfă în plus sau necomandată | comenzi, prețuri, recepții, stoc, consumuri (citire), întârzieri, facturi blocate (citire) |
| warehouse | înregistrează recepții și consumuri din stoc | comenzi deschise fără prețuri, recepții, stoc, consumuri |
| accounting | introduce facturi, aprobă sau respinge | facturi, comenzile și recepțiile legate (citire) |
| admin | utilizatori, cererile de ștergere a facturilor | utilizatori, jurnal de audit, cererile (fără sume) |

## Reguli de business (presupuneri, de trecut în README)

### Conturi
- Parola are minimum 5 caractere.
- Adminul poate dezactiva și reactiva conturi, dar nu își poate dezactiva propriul cont.
- Adminul poate schimba adresa de email a unui cont (cu ea se face autentificarea).
- "Am uitat parola": utilizatorul trimite din pagina de login o cerere cu un mesaj scurt, iar adminul setează parola nouă. Resetarea închide sesiunile deschise ale contului.
- Pentru parola uitată a adminului există `flask reset-password`.
- La login eșuat și la cererea de resetare, auditul arată "neautentificat" și emailul, niciodată parola.
- Limite cunoscute (de trecut în README): fără limitare a încercărilor de login, fără schimbarea parolei de către utilizator, fără editarea rolului.

### Comenzi și recepții
- O comandă are mai multe linii și poate primi mai multe recepții. Stări: open, partially_received, received, cancelled.
- Cantitatea rămasă = comandat - acceptat, minimum 0. Achizițiile pot închide o linie cu motiv; linia închisă nu mai apare ca întârziată. O comandă cu toate liniile primite sau închise devine received.
- La recepție, cantitatea până la restul comandat se acceptă automat. Surplusul și marfa necomandată se salvează ca linii separate, în starea pending, fără să intre în stoc.
- Achizițiile decid pentru o linie pending: accept (intră în stoc) sau reject (retur), cu motiv.
- Marfa necomandată acceptată poate fi facturată doar după ce Achizițiile creează o comandă de regularizare și leagă linia de recepție de o linie din ea.
- Dacă produsul nu există în catalog, Depozitul scrie o descriere. Achizițiile asociază sau creează produsul înainte de accept.
- Stocul este suma mișcărilor de stoc. Nu există un câmp de stoc editabil.
- O recepție greșită se corectează prin anulare cu motiv și mișcare inversă, apoi se reverifică facturile. Dacă marfa e deja acoperită de o factură aprobată, anularea e refuzată.

- Recepția o anulează Depozitul, cu motiv, doar în întregime (și dacă Achizițiile au decis deja pe linii ale ei).
- Marfa sosită pe o linie închisă intră în pending.
- Surplusul acceptat se adaugă la cantitatea acceptată a liniei, deci poate fi facturat la prețul comenzii.
- Data recepției o introduce Depozitul (implicit "acum"), nu poate fi în viitor.
- Regularizare: Achizițiile aleg linii necomandate acceptate de la același furnizor și completează prețul și moneda; comanda se creează direct `received`.
- O recepție anulată nu mai blochează comanda, dar liniile de comandă care apar în ea nu pot fi scoase.
- Depozitul alege doar dintre comenzile open și partially_received.
- Conexiunea folosește izolarea `READ COMMITTED`. Ordinea blocării: recepții, comenzi, linii de comandă.
- Numărul comenzii se generează automat: `PO-<anul comenzii>-0001`.
- Data așteptată nu poate fi înaintea datei comenzii.
- La o comandă cu recepții se mai poate schimba doar data așteptată.
- Anularea comenzii cere motiv. O linie închisă poate fi redeschisă.
- O comandă `received` nu se editează complet (se redeschide întâi o linie).
- Furnizorii și produsele se editează, dar nu se șterg.
- La editarea unei comenzi fără recepții se pot scoate linii; valorile vechi rămân în audit. "Documentele nu se șterg" se aplică comenzii.
- Data comenzii poate fi în viitor.

### Consum din stoc
- Depozitul scade din stoc cu cantitate și motiv. Stocul nu poate ajunge sub 0.
- Un consum greșit îl anulează Depozitul, cu motiv, prin mișcare inversă; rândul rămâne.
- O recepție din a cărei marfă s-a consumat nu poate fi anulată. Se presupune "primul intrat, primul ieșit".
- Consumul nu schimbă facturile: ele se verifică față de cantitatea acceptată pe comandă.
- Doar consum: nu există corecții de inventar.
- Depozitul pune pe fiecare produs un prag de avertizare (opțional). Un produs e "la limită" când stocul e egal sau sub prag; fără prag, la 0.
- Achizițiile văd produsele la limită. Meniul "Stoc" clipește doar pentru cele fără cantitate comandată și nesosită.
- Când un produs coboară la prag (consum, anulare de recepție sau prag nou deja atins), Achizițiile bifate primesc imediat un email, o singură dată, doar dacă nu e nimic comandat. Apoi rândul se repetă în sumar.
- La blocare, produsele se blochează ultimele (după recepții, comenzi, linii), în ordinea id-ului.

### Facturi
- O factură se leagă de cel mult o comandă a aceluiași furnizor. O comandă poate avea mai multe facturi.
- Prețurile unitare sunt fără TVA. Fiecare linie are cota ei de TVA.
- (furnizor, număr normalizat) este unic în baza de date. Dublura este refuzată la salvare, cu mesaj clar, și încercarea intră în audit.
- Data facturii nu poate fi în viitor.
- Factură greșită: Contabilitatea cere ștergerea cu motiv, adminul aprobă sau refuză. Doar pentru facturi neaprobate. "Ștearsă" înseamnă stare `cancelled`: rândul rămâne, dispare din liste și numărul se eliberează.
- O factură neaprobată și nerespinsă poate fi editată și apoi se reverifică. Cursul se ia din nou doar dacă se schimbă data sau moneda; totalul în RON urmează totalul editat.
- Numărul normalizat ignoră literele mari și mici, spațiile și `- / . _`.
- TVA se calculează și se rotunjește pe fiecare linie. În RON se convertește totalul cu TVA.
- `PRICE_TOLERANCE` este o sumă pe unitate, în moneda comenzii, în ambele sensuri.
- O factură `ready` își păstrează cantitatea: una mai veche, deblocată mai târziu, nu i-o ia.
- O factură fără curs rămâne `pending_rate`, cu problemele afișate. Respingerea cere motiv.
- Stări: pending_rate, blocked, ready, approved, rejected, cancelled.
- Dacă marfa acceptată scade, facturile `ready` își păstrează cantitatea în ordinea introducerii. O factură editată își pierde rezervarea și se verifică din nou.
- Reverificare și după editarea sau anularea unei comenzi. O factură pending_rate primește și verificările de potrivire, dar nu poate fi aprobată până are curs.
- Cantitate disponibilă pe linia de comandă = acceptat - cantități din facturile ready și approved. Facturile blocked, rejected și pending_rate nu consumă cantitate. La reverificare, factura curentă nu se numără pe ea însăși. Mai multe linii din aceeași factură pe aceeași linie de comandă se adună.
- Facturile se reverifică în ordinea introducerii, după fiecare recepție, decizie sau anulare. O factură approved nu se reverifică.

| Problemă | Rezultat | Aprobare cu excepție |
|---|---|---|
| Fără comandă sau linie fără linie de comandă | blocked | NU |
| Cantitate mai mare decât cea disponibilă | blocked | NU |
| Preț diferit peste `PRICE_TOLERANCE` (implicit 0) | blocked | Da, accounting, cu motiv |
| Monedă diferită de a comenzii (prețurile nu se compară automat) | blocked | Da, cu motiv |
| Total net, TVA sau total diferit de calculul din linii (toleranță 0.01) | blocked | Da, cu motiv |

Excepția e posibilă doar dacă TOATE problemele active o permit și există curs. Factura aprobată prin excepție consumă cantitate.

### Curs valutar (BNR)
- Pentru RON cursul este 1. Pentru EUR se ia ultimul curs publicat până la data facturii, inclusiv.
- Dacă data facturii este azi, într-o zi lucrătoare, și cursul de azi lipsește, factura rămâne pending_rate. În weekend se ia ultimul curs publicat.
- Dacă BNR nu răspunde sau răspunsul e invalid: pending_rate și reîncercare. Nu se folosește niciodată un curs presupus.
- Pentru date vechi se folosește arhiva anuală. La început de an, dacă nu există curs până la data cerută, se caută în anul anterior.
- Pe factură se salvează cursul, data cursului, sursa și totalul în RON. Nu se recalculează ulterior.
- Adrese verificate la 30.11.2026: https://curs.bnr.ro/nbrfxrates.xml și https://curs.bnr.ro/files/xml/years/nbrfxrates<an>.xml (www.bnr.ro redirecționează la prima pagină). Parserul nu depinde de schema din namespace.
- "Zi lucrătoare" = luni-vineri, fără sărbătorile legale din România (biblioteca `holidays`). În zilele libere se ia ultimul curs publicat.
- Ține cont de atributul `multiplier`.

### Notificări
| Eveniment | Destinatar |
|---|---|
| Linie de comandă cu termen depășit și cantitate rămasă | purchasing |
| Linie de recepție pending | purchasing |
| Factură blocked, cu motivele | accounting și purchasing |
| Produs la limită (stoc egal sau sub prag) și nimic comandat; plus email imediat la coborârea la prag | purchasing |
| Factură pending_rate de mai mult de o zi lucrătoare | accounting |

- Implicit `MAIL_BACKEND=console` (nu se trimite nimic). Trimiterea reală se face prin SMTP (Gmail, cu parolă de aplicație), configurată doar în `.env`. Testele folosesc mereu `console`.
- Primesc email doar conturile bifate de admin; implicit sunt toate debifate. Doar purchasing și accounting au ceva de primit.
- Admin are butonul "Trimite acum", care trimite imediat conturilor bifate.
- Un email sumar pentru fiecare utilizator activ și bifat care are ceva de văzut, cel mult o dată într-un interval de `DIGEST_INTERVAL_HOURS` ore (implicit 4). Nu se trimit emailuri goale.
- Fiecare rând se repetă în fiecare interval până se rezolvă.
- "pending_rate de mai mult de o zi lucrătoare" = de la ziua introducerii au trecut cel puțin două zile lucrătoare.
- Emailurile nu conțin prețuri; la facturile blocate se trimit tipurile problemelor, nu detaliile.
- Unicitate pe (utilizator, data sumarului, interval) în baza de date. O rulare repetată nu trimite dubluri (în afară de "Trimite acum"), iar un eșec poate fi reîncercat.
- Eroarea la un destinatar nu îi oprește pe ceilalți.

## Mod de lucru
- Lucrează la un singur pas din PLAN.md. Prezintă întâi planul scurt și așteaptă confirmarea.
- La final rulează testele, spune ce ai verificat și ce nu, și explică deciziile importante pe scurt.
- Nu trece la pasul următor și nu face commit fără confirmarea mea.
- Dacă o regulă e neclară sau contradictorie, întreabă. Nu inventa reguli noi.
