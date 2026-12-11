#!/usr/bin/env python3
"""Ușa lacătului: paznicul mic, fără biblioteci, chemat de hook-urile pluginului la fiecare unealtă.

Lucrează numai într-un folder care are privat/. Acolo:
  pre   Read, Grep, Glob spre privat/  → pornește lacătul (lacat.py paznic): copii pseudonimizate, acces refuzat
        Edit, Write spre privat/       → refuzat: originalele nu se modifică
        Bash, PowerShell cu „privat”   → refuzat: fără drumuri ocolite
  post  după Write, Edit, Bash         → lacat.py reintregire (de-reintregit/ → privat/finale/, curăță ieșirea comenzilor)
În orice alt folder nu face nimic, așa că nu încetinește alte proiecte.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys

AICI = pathlib.Path(__file__).resolve().parent
LACAT = AICI / "lacat.py"
SCRIERE = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
CITIRE = {"Read", "Grep", "Glob"}
COMENZI = {"Bash", "PowerShell"}


def refuz(motiv: str) -> None:
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                             "permissionDecisionReason": motiv}}, ensure_ascii=False))


def lacat(comanda: str, date: dict) -> subprocess.CompletedProcess:
    uv = shutil.which("uv") or "uv"
    return subprocess.run([uv, "run", "--script", "--quiet", str(LACAT), comanda],
                          input=json.dumps(date, ensure_ascii=False), capture_output=True, text=True,
                          encoding="utf-8", env=os.environ)


def in_privat(date: dict, privat: pathlib.Path) -> bool:
    ti = date.get("tool_input") or {}
    cwd = pathlib.Path(date.get("cwd") or privat.parent)
    for camp in ("file_path", "path", "notebook_path"):
        v = ti.get(camp)
        if v:
            p = pathlib.Path(v)
            p = (p if p.is_absolute() else cwd / p).resolve()
            if p == privat or privat in p.parents:
                return True
    for camp in ("pattern", "glob"):
        if re.search(r"(^|[/\\*])privat([/\\]|$)", str(ti.get(camp) or "")):
            return True
    return False


def main() -> None:
    for flux in (sys.stdin, sys.stdout, sys.stderr):
        try:
            flux.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    faza = sys.argv[1] if len(sys.argv) > 1 else "pre"
    try:
        date = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        return
    proiect = pathlib.Path(os.environ.get("CLAUDE_PROJECT_DIR") or date.get("cwd") or os.getcwd()).resolve()
    privat = proiect / "privat"
    if not privat.is_dir():
        return
    unealta = date.get("tool_name", "")
    if faza == "pre":
        if unealta in SCRIERE and in_privat(date, privat):
            refuz("🔒 Lacătul: originalele din privat/ nu se modifică. Documentele cu etichete se scriu în "
                  "de-reintregit/, restul în rezultate/.")
        elif unealta in COMENZI and re.search(r"privat", str((date.get("tool_input") or {}).get("command", "")), re.I):
            refuz("🔒 Lacătul: comenzile spre privat/ sunt oprite. Un document din privat/ îl ceri cu Read, "
                  "pe calea lui, iar lacătul îți spune ce copie pseudonimizată să citești.")
        elif unealta in CITIRE and in_privat(date, privat):
            r = lacat("paznic", date)
            if r.returncode == 0 and r.stdout.strip():
                print(r.stdout.strip())
            else:  # lacătul nu a putut lucra: privat/ rămâne închis
                refuz("🔒 Lacătul n-a putut face copiile, deci privat/ rămâne închis. Eroarea: "
                      + (r.stderr.strip().splitlines() or ["necunoscută"])[-1]
                      + " Verifică lacătul cu skill-ul lacatul-cabinetului.")
    elif faza == "post":
        if unealta in COMENZI or (proiect / "de-reintregit").is_dir():
            r = lacat("reintregire", date)
            if r.returncode == 0 and r.stdout.strip():
                print(r.stdout.strip())


if __name__ == "__main__":
    main()
