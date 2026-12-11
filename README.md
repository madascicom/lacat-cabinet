# Lacătul cabinetului (`lacat-cabinet`)

Plugin pentru Claude (Claude Code / aplicația Claude) care păzește folderul `privat/` dintr-un proiect:
Claude nu vede documentele originale ale pacienților. Lacătul face local, pe calculator, copii pseudonimizate
(nume, CNP, adrese, telefoane, date devin etichete ca `[PERSOANA_1]`) și pune la loc datele reale în documentele
care trebuie să plece la oameni.

- `lacat/lacat.py` – lacătul: pseudonimizare (Presidio + spaCy `ro_core_news_md`), OCR local (RapidOCR), reîntregire
- `lacat/usa.py` – paznicul chemat de hook-uri la fiecare unealtă
- `lacat/presidio_ro_anonymizer.py` – anonimizatorul pentru limba română ([presidio-romanian-anonymizer](https://github.com/madascicom/presidio-romanian-anonymizer))
- `skills/lacatul-cabinetului/` – instrucțiunile pentru Claude (instalare, verificare, mod de lucru)

Lucrează numai în folderele care au `privat/`; în rest nu face nimic.

## Instalare

Necesită [`uv`](https://docs.astral.sh/uv/). În Claude Code:

```
/plugin marketplace add madascicom/lacat-cabinet
/plugin install lacat-cabinet@lacat-cabinet
```

Verificare (prima rulare descarcă câteva sute de MB):

```
uv run --script lacat/lacat.py verifica
```

## Limite

Instrument de curs. Reduce mult riscul, dar nu e un anonimizator certificat, iar o copie pseudonimizată rămâne,
legal, dată personală.

Licență: MIT.
