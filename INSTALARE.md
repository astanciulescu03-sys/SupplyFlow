# Tutorial de instalare (Windows)

Pași pentru un calculator pe care nu e instalat nimic. Durează aproximativ 30 de minute și are nevoie de internet.

## 1. Programele necesare

| Program | De unde | La instalare |
|---|---|---|
| Python 3.12 | https://www.python.org/downloads/ | bifați **Add python.exe to PATH** |
| Git | https://git-scm.com/download/win | variantele implicite |
| **MySQL 8.4 LTS** | **https://dev.mysql.com/downloads/mysql/8.4.html** | vedeți mai jos |

### MySQL 8.4

1. Pe pagina de mai sus alegeți **Windows (x86, 64-bit), MSI Installer**. Dacă apare ecranul de autentificare, linkul „No thanks, just start my download” descarcă fără cont.
2. Rulați instalatorul, apoi **MySQL Configurator** (pornește la final sau din meniul Start). Serverul nu pornește până nu e configurat.
3. În Configurator: păstrați portul `3306`, alegeți o parolă pentru `root` (**notați-o**) și lăsați bifată instalarea ca serviciu Windows, cu pornire automată.

Dacă instalatorul sau serverul se plâng de o bibliotecă lipsă, instalați [Microsoft Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist).

Deschideți o fereastră **nouă** de PowerShell și verificați:

```powershell
python --version
git --version
```

## 2. Codul și dependențele

```powershell
cd $HOME
git clone https://github.com/astanciulescu03-sys/SupplyFlow.git
cd SupplyFlow
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Toate comenzile de mai jos se rulează din folderul `SupplyFlow`.

## 3. Bazele de date

Din meniul Start deschideți **MySQL 8.4 Command Line Client**, introduceți parola de `root` și lipiți, cu o parolă aleasă de voi în loc de `parola_aleasa`:

```sql
CREATE DATABASE aprovizionare CHARACTER SET utf8mb4;
CREATE DATABASE aprovizionare_test CHARACTER SET utf8mb4;
CREATE USER 'app_user'@'localhost' IDENTIFIED BY 'parola_aleasa';
GRANT ALL PRIVILEGES ON aprovizionare.* TO 'app_user'@'localhost';
GRANT ALL PRIVILEGES ON aprovizionare_test.* TO 'app_user'@'localhost';
exit
```

Sfat: o parolă doar din litere și cifre vă scutește de codificarea de la pasul următor.

## 4. Fișierul `.env`

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
notepad .env
```

În Notepad:
- la `SECRET_KEY` puneți șirul afișat de a doua comandă;
- în `DATABASE_URL` și `TEST_DATABASE_URL` înlocuiți `PAROLA` cu parola de la pasul 3. Caracterele speciale se codifică: `@` = `%40`, `:` = `%3A`, `/` = `%2F`, `#` = `%23`, `%` = `%25`;
- salvați.

`.env` conține parole: nu îl puneți în Git și nu îl trimiteți nimănui.

## 5. Pornirea

```powershell
.\.venv\Scripts\python.exe -m flask db upgrade
.\.venv\Scripts\python.exe -m flask seed-demo
.\.venv\Scripts\python.exe -m flask run
```

`seed-demo` cere o parolă (minimum 5 caractere) pentru conturile demo și merge doar într-o bază fără date.

Deschideți http://localhost:5000 și intrați cu unul dintre conturi:

| Email | Rol |
|---|---|
| admin@demo.ro | Administrator |
| achizitii@demo.ro | Achiziții |
| depozit@demo.ro | Depozit |
| contabil@demo.ro | Contabilitate |

Aplicația se oprește cu **Ctrl+C**. Data viitoare ajunge `.\.venv\Scripts\python.exe -m flask run`.

## 6. Opțional: emailuri prin Gmail

Fără acest pas, emailurile doar se afișează în terminal.

1. În contul Google activați verificarea în 2 pași, apoi creați o parolă de aplicație: https://myaccount.google.com/apppasswords
2. În `.env` modificați liniile existente:
   ```
   MAIL_BACKEND=smtp
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587
   SMTP_TLS=true
   SMTP_USER=adresa.voastra@gmail.com
   SMTP_PASSWORD=cele16caractere
   MAIL_FROM=adresa.voastra@gmail.com
   APP_URL=http://localhost:5000
   ```
   Codul de 16 caractere se scrie **fără spații**.
3. Reporniți aplicația.
4. Ca **Admin**: la **Utilizatori** puneți o adresă reală pe un cont de Achiziții sau Contabilitate (cu ea se face apoi autentificarea). La **Notificări email** porniți comutatorul, apăsați **Salvează**, apoi **Trimite acum**.

Trimiterea automată se configurează din README, la „Sarcini programate”.

## 7. Actualizarea unei instalări existente

```powershell
git pull
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m flask db upgrade
```

## Probleme frecvente

| Ce vedeți | Ce faceți |
|---|---|
| `python` nu e recunoscut sau se deschide Microsoft Store | reinstalați Python cu **Add python.exe to PATH**, apoi deschideți un PowerShell nou |
| `Can't connect to MySQL server` | porniți serviciul MySQL: Start → **Services** → `MySQL84` → Start |
| `Access denied for user 'app_user'` | parola din `.env` diferă de cea de la pasul 3 |
| `Lipsește variabila ...` | completați linia respectivă în `.env` |
| `Unknown column ...` | rulați `flask db upgrade` |
| Portul 5000 e ocupat | `.\.venv\Scripts\python.exe -m flask run --port 5001` |
| Pagina arată fără culori și stiluri | verificați internetul (Bootstrap se încarcă online) și apăsați **Ctrl+F5** |
| Ați uitat o parolă | `.\.venv\Scripts\python.exe -m flask reset-password` |
