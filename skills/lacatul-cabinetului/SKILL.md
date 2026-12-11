---
name: lacatul-cabinetului
description: Lacătul cabinetului (pluginul lacat-cabinet). Folosește-l când medicul cere să instalezi, să verifici sau să pornești lacătul, când un acces la privat/ e refuzat cu „🔒”, sau când lucrezi cu documente de pacient într-un folder care are privat/, pseudonimizat/ și de-reintregit/.
---

# Lacătul cabinetului

Lacătul păzește folderul `privat/` din proiectul deschis. Claude nu vede originalele: lacătul face pe calculatorul
medicului copii pseudonimizate (nume, CNP, adrese, telefoane, date devin etichete) și pune la loc datele reale în
documentele care trebuie să plece la oameni. Programul stă în acest plugin, în `../../lacat/` față de folderul acestui
skill: `lacat.py` (lacătul), `usa.py` (paznicul chemat de hook-uri).

## Instalare și verificare

1. `uv` trebuie să existe: `uv --version`. Dacă lipsește, îl instalezi, cu acordul medicului:
   - macOS: `curl -LsSf https://astral.sh/uv/install.sh | sh` (apoi `~/.local/bin/uv` până la repornirea aplicației)
   - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
     (apoi `%USERPROFILE%\.local\bin\uv.exe` până la repornirea aplicației)
2. Verificarea, care la prima rulare descarcă tot ce trebuie (Python, anonimizatorul, modelul de limbă română, OCR-ul;
   câteva sute de MB, câteva minute): `uv run --script "<calea pluginului>/lacat/lacat.py" verifica`. Calea pluginului
   e folderul de două niveluri deasupra acestui skill. Spui înainte cât durează, ca să nu creadă că s-a blocat.
3. Proba: ceri cu Read `privat/proba-lacat`. Trebuie să vină refuzul „🔒 Lacătul e instalat și răspunde.” Dacă vine
   altceva (fișier inexistent, eroare „uv”), lacătul nu pornește din aplicație: medicul închide aplicația de tot și o
   redeschide; dacă tot nu merge, repornește calculatorul.

Nu încerci ocolișuri (alt Python, `pip`, instalări globale).

## Cum lucrezi când lacătul e activ

- Un document din `privat/` îl ceri cu Read, pe calea lui. Lacătul refuză și îți spune ce copie să citești din
  `pseudonimizat/`. Lista copiilor: `pseudonimizat/INDEX.md`. Nu cauți alt drum spre `privat/` (comenzi, copieri):
  lacătul le refuză oricum.
- Etichetele (`[PERSOANA_1]`, `[CNP_1]`, `[DATA_2 | ziua 6]`) se scriu exact așa. Nu ghicești cine sunt. O dată nouă,
  calculată de tine, o scrii `[ziua N]`. Unde trebuie doar inițiale: `[PERSOANA_1 | inițiale]`.
- Documentele care pleacă la pacient, la alți medici sau la autorități le scrii în `de-reintregit/`, cu etichete.
  Lacătul pune la loc datele reale în `privat/finale/` și deschide documentul pentru medic. Tu nu-l vezi.
- Ce e pentru congres, pentru studenți sau pentru public se scrie fără etichete și fără identificatori, în `rezultate/`.
- Cele două liste ale clinicii, citite la fiecare copie nouă: `cabinet/exceptii-anonimizare.txt` (ce nu se ascunde)
  și `cabinet/de-ascuns-mereu.txt` (ce se ascunde mereu). Le schimbi numai cu acordul medicului.

Lacătul e un instrument de curs. Reduce mult riscul, dar nu e un anonimizator certificat, iar o copie pseudonimizată
rămâne, legal, dată personală.
