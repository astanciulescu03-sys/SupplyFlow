# SupplyFlow: flux de aprovizionare

Aplicație web internă pentru o firmă cu un depozit și trei echipe: Achiziții, Depozit și Contabilitate.

## Problema

Fără un sistem comun se plătesc facturi pentru marfă care nu a sosit, se ratează facturi greșite, stocul nu e cunoscut, iar întârzierile se observă târziu.

## Ce face aplicația

- **Achiziții:** furnizori, produse, comenzi cu mai multe linii, întârzieri, decizii pentru marfa în plus sau necomandată, regularizare, citirea facturilor blocate.
- **Depozit:** comenzi deschise **fără prețuri**, recepții (și în tranșe), anularea unei recepții greșite, stoc, consum din stoc.
- **Contabilitate:** facturi în RON sau EUR, curs BNR automat, comparația comandat / acceptat / facturat, aprobare, respingere, aprobare cu excepție.
- **Admin:** utilizatori, resetare de parole, cereri de ștergere a facturilor, jurnal de audit (cine, ce, când).
- **Actualizări:** pagina facturii, lista de facturi și stocul anunță când datele s-au schimbat (verificare la 10 secunde); clipirea din meniu se actualizează singură.
- **Email:** un sumar cu ce întârzie și ce e blocat, repetat la câteva ore, pentru conturile bifate de admin.

Tehnologii: Python, Flask, Jinja2 și Bootstrap, MySQL 8.4, SQLAlchemy cu Flask-Migrate, pytest.

## Instalare și pornire (Windows)

Pentru un calculator pe care nu e instalat nimic, urmați **[tutorialul de instalare](INSTALARE.md)**. [Descărcare MySQL 8.4 LTS](https://dev.mysql.com/downloads/mysql/8.4.html).

Aveți nevoie de Python 3.12, Git și MySQL 8.4. Internetul este necesar pentru cursul BNR și pentru stilurile Bootstrap (CDN).

### 1. Codul și dependențele (PowerShell)

```powershell
git clone https://github.com/astanciulescu03-sys/SupplyFlow.git
cd SupplyFlow
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 2. Bazele de date

Deschideți **MySQL 8.4 Command Line Client** (din meniul Start), intrați cu parola de `root` și rulați, cu o parolă aleasă de voi:

```sql
CREATE DATABASE aprovizionare CHARACTER SET utf8mb4;
CREATE DATABASE aprovizionare_test CHARACTER SET utf8mb4;
CREATE USER 'app_user'@'localhost' IDENTIFIED BY 'parola_aleasa';
GRANT ALL PRIVILEGES ON aprovizionare.* TO 'app_user'@'localhost';
GRANT ALL PRIVILEGES ON aprovizionare_test.* TO 'app_user'@'localhost';
```

### 3. Configurarea

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
```

În `.env`:
- puneți în `SECRET_KEY` șirul afișat de a doua comandă;
- înlocuiți `PAROLA` în `DATABASE_URL` și `TEST_DATABASE_URL`. Caracterele speciale se codifică: `@` = `%40`, `:` = `%3A`, `/` = `%2F`, `#` = `%23`, `%` = `%25`.

### 4. Schema, datele demo și pornirea

```powershell
.\.venv\Scripts\python.exe -m flask db upgrade
.\.venv\Scripts\python.exe -m flask seed-demo
.\.venv\Scripts\python.exe -m flask run
```

Aplicația este la http://localhost:5000.

`seed-demo` cere o parolă (minimum 5 caractere) pentru conturile demo și merge doar într-o bază fără date. Este **doar pentru demonstrație**.

Fără date demo, primul cont se creează cu `flask create-admin`.

## Conturi demo

| Email | Rol |
|---|---|
| admin@demo.ro | Administrator |
| achizitii@demo.ro | Achiziții |
| depozit@demo.ro | Depozit |
| contabil@demo.ro | Contabilitate |

Parola este cea aleasă la `seed-demo`. Folosiți ferestre private ca să fiți autentificat cu mai multe conturi deodată.

## Scenariu de test de 5 minute

Pornind de la datele demo:

1. **Achiziții:** la **Întârziate** apar liniile cu termen depășit. La **În așteptare** sunt un surplus de rulmenți și o cutie necomandată.
2. **Contabilitate:** `ALF-2001` este **blocată** (facturat 100, sosit 70). `ALF-2002` este **gata de aprobare**; aprobați-o. `EP-88` (EUR) are preț diferit: se poate aproba doar cu motiv.
3. **Depozit:** în **Comenzi deschise** nu există prețuri. Faceți o recepție de 30 pachete pe comanda cu șuruburi.
4. **Contabilitate:** `ALF-2001` a devenit **gata de aprobare**, fără nicio altă acțiune.
5. **Depozit:** anulați ultima recepție, cu motiv. `ALF-2001` redevine blocată.
6. **Achiziții:** acceptați surplusul. Pentru cutia necomandată adăugați produsul în catalog, acceptați-o, apoi creați comanda din **Regularizare**.
7. **Contabilitate:** introduceți din nou o factură `alf 2002` de la Alfa Feronerie: este refuzată ca dublură.
8. **Admin:** în **Jurnal de audit** apar toate acțiunile de mai sus.
9. Emailul zilnic, afișat în consolă: `.\.venv\Scripts\python.exe -X utf8 -m flask send-digest --dry-run`

## Sarcini programate

| Comandă | Când | Ce face |
|---|---|---|
| `flask send-digest` | la fiecare oră | trimite sumarul, cel mult o dată la `DIGEST_INTERVAL_HOURS` ore (implicit 4); `--dry-run` doar îl afișează |
| `flask retry-rates` | la fiecare oră | ia cursul pentru facturile care îl așteaptă |

În **Command Prompt** (nu PowerShell), cu calea voastră în loc de `C:\cale\SupplyFlow`:

```bat
schtasks /Create /TN "SupplyFlow sumar" /SC HOURLY /TR "\"C:\cale\SupplyFlow\scripts\run_task.cmd\" send-digest"
schtasks /Create /TN "SupplyFlow curs" /SC HOURLY /TR "\"C:\cale\SupplyFlow\scripts\run_task.cmd\" retry-rates"
```

Rezultatul se scrie în `instance\tasks.log`. Sarcinile rulează cât timp utilizatorul care le-a creat este autentificat în Windows.

### Email

Primesc doar conturile bifate în **Admin → Notificări email** (implicit niciunul). Butonul **Trimite acum** de acolo trimite imediat, pentru probe. Adresa unui cont se schimbă din **Admin → Utilizatori**.

Implicit `MAIL_BACKEND=console`: emailurile sunt afișate, **nu se trimit**, dar un sumar afișat este notat ca trimis.

Pentru trimitere prin Gmail, în `.env` (nu în `.env.example` și nu în Git):

```
MAIL_BACKEND=smtp
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_TLS=true
SMTP_USER=contul.proiectului@gmail.com
SMTP_PASSWORD=parola_de_aplicatie_16_caractere
MAIL_FROM=contul.proiectului@gmail.com
APP_URL=http://localhost:5000
```

Parola de aplicație se creează la https://myaccount.google.com/apppasswords, după activarea verificării în 2 pași. După modificarea `.env`, reporniți aplicația.

## Teste

```powershell
.\.venv\Scripts\python.exe -m pytest
```

Testele rulează **doar** pe `aprovizionare_test`, pe care o golesc, și refuză orice altă bază. Nu folosesc internetul: cursurile vin din `tests/fixtures`.

## Presupuneri (reguli de business)

**Comenzi și recepții**
- Număr automat: `PO-<an>-0001`. Data așteptată nu poate preceda data comenzii.
- Restul unei linii = comandat - acceptat, minimum 0. O linie poate fi închisă cu motiv și redeschisă.
- Până la rest, marfa se acceptă automat. Surplusul, marfa necomandată și cea sosită pe o linie închisă așteaptă decizia Achizițiilor și nu intră în stoc.
- Surplusul acceptat poate fi facturat la prețul comenzii. Marfa necomandată se facturează după regularizare.
- La o comandă cu recepții se mai schimbă doar data așteptată.
- Recepția o anulează Depozitul, în întregime, cu motiv. Se refuză dacă marfa e acoperită de o factură aprobată.
- Stocul este suma mișcărilor de stoc.
- Depozitul consumă din stoc cu motiv; stocul nu scade sub 0. Un consum greșit se anulează cu motiv.
- O recepție din care s-a consumat (primul intrat, primul ieșit) nu se poate anula. Consumul nu schimbă facturile.
- Depozitul pune un prag de avertizare pe produs. La stoc egal sau sub prag (fără prag: la 0) și nimic comandat, Achizițiile primesc un email imediat, iar produsul rămâne în sumarul periodic.

**Facturi**
- Cel mult o comandă, a aceluiași furnizor. Prețuri fără TVA; TVA calculat și rotunjit pe linie.
- Numărul este unic pe furnizor, ignorând literele mari/mici, spațiile și `- / . _`.
- O factură `ready` sau `approved` ocupă cantitate; `blocked`, `pending_rate` și `rejected` nu.
- `PRICE_TOLERANCE` (implicit 0) este o sumă pe unitate, în ambele sensuri.
- Aprobare cu excepție, cu motiv, doar pentru preț, monedă și totaluri. Niciodată pentru lipsa comenzii sau cantitate.
- Factură greșită: se editează sau se cere ștergerea, pe care o aprobă adminul. "Ștearsă" înseamnă anulată: rămâne în istoric, iar numărul se eliberează.

**Curs BNR**
- Se ia ultimul curs publicat până la data facturii. Dacă data e azi, în zi lucrătoare, și cursul lipsește, factura așteaptă.
- Zi lucrătoare: luni-vineri, fără sărbătorile legale.
- Dacă BNR nu răspunde sau răspunsul e invalid, nu se presupune niciun curs.
- Totalul în RON = totalul cu TVA x curs. Nu se recalculează, în afară de cazul editării facturii.
- Sursa: `https://curs.bnr.ro/nbrfxrates.xml` și arhivele anuale.

**Conturi:** parola are minimum 5 caractere; resetarea o face adminul la cerere.

## Drepturi de acces

Implicit, orice rută cere autentificare. Excepții: login, „Am uitat parola” și fișierele statice. În plus, fiecare rută verifică rolul pe server. Rolul și starea contului se citesc la fiecare cerere. Inventarul de mai jos este verificat de `tests/test_security_access.py`.

| Rute | Metode | Cine are acces |
|---|---|---|
| `/login`, `/parola-uitata` | GET, POST | oricine |
| `/static/…` | GET | oricine |
| `/` | GET | orice utilizator autentificat |
| `/logout` | POST | orice utilizator autentificat |
| `/achizitii/`, `/achizitii/intarziate`, `/achizitii/stoc` | GET | Achiziții |
| `/achizitii/comenzi/noua`, `/achizitii/comenzi/<id>/editare` | GET, POST | Achiziții |
| `/achizitii/comenzi/<id>` | GET | Achiziții |
| `/achizitii/comenzi/<id>/data`, `/achizitii/comenzi/<id>/anulare` | POST | Achiziții |
| `/achizitii/linii/<id>/inchide`, `/achizitii/linii/<id>/redeschide` | POST | Achiziții |
| `/achizitii/in-asteptare` | GET | Achiziții |
| `/achizitii/in-asteptare/<id>` | POST | Achiziții |
| `/achizitii/regularizare` | GET, POST | Achiziții |
| `/achizitii/receptii`, `/achizitii/receptii/<id>` | GET | Achiziții |
| `/achizitii/facturi-blocate`, `/achizitii/facturi-blocate/<id>` | GET | Achiziții |
| `/achizitii/furnizori`, `/achizitii/produse` | GET | Achiziții |
| `/achizitii/furnizori/nou`, `/achizitii/furnizori/<id>`, `/achizitii/produse/nou`, `/achizitii/produse/<id>` | GET, POST | Achiziții |
| `/depozit/`, `/depozit/receptii`, `/depozit/receptii/<id>`, `/depozit/stoc` | GET | Depozit |
| `/depozit/receptii/noua`, `/depozit/comenzi/<id>/receptie` | GET, POST | Depozit |
| `/depozit/receptii/<id>/anulare`, `/depozit/consum`, `/depozit/consumuri/<id>/anulare`, `/depozit/produse/<id>/prag` | POST | Depozit |
| `/depozit/consumuri`, `/depozit/stoc/versiune` | GET | Depozit |
| `/achizitii/stoc/versiune`, `/achizitii/meniu/stare` | GET | Achiziții |
| `/contabilitate/facturi/versiune`, `/contabilitate/facturi/<id>/versiune` | GET | Contabilitate |
| `/achizitii/consumuri` | GET | Achiziții |
| `/contabilitate/`, `/contabilitate/facturi/<id>`, `/contabilitate/facturi/totaluri` | GET | Contabilitate |
| `/contabilitate/facturi/noua`, `/contabilitate/facturi/<id>/editare` | GET, POST | Contabilitate |
| `/contabilitate/facturi/<id>/aprobare`, `…/respingere`, `…/cerere-stergere` | POST | Contabilitate |
| `/contabilitate/comenzi/<id>`, `/contabilitate/receptii/<id>` (doar cele legate de facturi) | GET | Contabilitate |
| `/admin/utilizatori`, `/admin/audit`, `/admin/cereri-facturi` | GET | Admin |
| `/admin/utilizatori/nou`, `/admin/utilizatori/<id>/parola`, `/admin/utilizatori/<id>/email`, `/admin/notificari` | GET, POST | Admin |
| `/admin/notificari/trimite` | POST | Admin |
| `/admin/utilizatori/<id>/dezactiveaza`, `…/reactiveaza`, `/admin/cereri-facturi/<id>` | POST | Admin |

## Decizii tehnice

- **Logica în servicii** (`app/services/`); rutele validează și verifică drepturile pe server.
- **Blocări** `SELECT ... FOR UPDATE` în ordine fixă (recepții, comenzi, linii, facturi), ca două cereri simultane să nu plătească aceeași marfă.
- **`READ COMMITTED`** în loc de `REPEATABLE READ`: după blocare se citesc date actuale.
- **Audit în aceeași tranzacție** cu modificarea; jurnalul nu se editează și nu se șterge din aplicație.
- **Doar `Decimal`** pentru bani, cantități și curs.
- **Timpi în UTC**, afișați în Europe/Bucharest.
- **Depozitul primește obiecte fără preț**, nu doar o pagină care îl ascunde.
- **Fără dubluri:** cod unic pe formularul de recepție; unicitate în baza de date pentru număr de factură și pentru sumar (utilizator, zi, interval).

## Limite cunoscute

- Parole de minimum 5 caractere și fără limitare a încercărilor de login.
- Utilizatorul nu își poate schimba singur parola; rolul unui cont nu se editează.
- Jurnalul de audit conține valorile facturilor, deci adminul le vede acolo.
- Depozitul vede textul motivului scris de Achiziții la acceptarea sau respingerea mărfii. E text liber: nu scrieți prețuri în el.
- Un singur depozit; ieșirile din stoc sunt doar consumuri (fără corecții de inventar sau transferuri).
- Doar RON și EUR; prețul unitar are 2 zecimale (articolele mărunte se comandă pe pachet).
- `flask run` este serverul de dezvoltare: pentru producție sunt necesare un server WSGI și HTTPS.
- Bootstrap se încarcă de pe CDN.

## Pași următori

Import din Excelul Achizițiilor, atașarea PDF-ului facturii, panou de sinteză, export CSV, limitarea încercărilor de login.

## Structura

```
app/blueprints/   rute pe roluri
app/services/     logica de business
app/models/       tabele
migrations/       schema bazei de date
tests/            teste (MySQL)
scripts/          pornirea sarcinilor programate
```
