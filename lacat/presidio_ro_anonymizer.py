#!/usr/bin/env python3
"""
Romanian PII anonymizer built on Microsoft Presidio.

Stack (all free / open source):
  - Presidio Analyzer (MIT) as the framework
  - spaCy `ro_core_news_md` as the Romanian NER engine (names, locations, dates)
  - Custom recognizers:
      * Romanian CNP (personal numeric code) with checksum validation
      * Grouped health-card numbers, insurance-file numbers, and labeled addresses
  - Presidio predefined recognizers: Email, Phone (RO region), IBAN

Why this exists: out of the box, Presidio is English-oriented. It has no Romanian
NER model configured and no CNP recognizer, so on Romanian text it finds almost
nothing. This script wires the pieces together (and works around a subtle gotcha:
when you build your own RecognizerRegistry, you MUST add `SpacyRecognizer`
explicitly, otherwise NER silently returns nothing).

Usage:
    python presidio_ro_anonymizer.py document.txt                # print anonymized text
    python presidio_ro_anonymizer.py document.txt -o out.txt     # save anonymized text
    python presidio_ro_anonymizer.py folder_with_txts -o outdir  # batch mode

Requires:
    pip install "presidio-analyzer>=2.2.356" "spacy>=3.7,<4"
    python -m spacy download ro_core_news_md

License: MIT
"""

import argparse
import json
import pathlib
import re
import sys
from collections import Counter
from datetime import date
from tempfile import NamedTemporaryFile
from typing import ClassVar

import spacy
import tldextract
from presidio_analyzer import (
    AnalyzerEngine,
    Pattern,
    PatternRecognizer,
    RecognizerRegistry,
)
from presidio_analyzer.nlp_engine import NlpEngineProvider
from presidio_analyzer.predefined_recognizers import (
    EmailRecognizer,
    IbanRecognizer,
    PhoneRecognizer,
    SpacyRecognizer,
)

# ---------------------------------------------------------------------------
# Custom recognizers
# ---------------------------------------------------------------------------

CNP_WEIGHTS = [2, 7, 9, 1, 4, 6, 3, 5, 8, 2, 7, 9]
CNP_CENTURIES = {"1": 1900, "2": 1900, "3": 1800, "4": 1800, "5": 2000, "6": 2000}
MODEL_NAME = "ro_core_news_md"


def cnp_checksum_valid(cnp: str) -> bool:
    """Check the structure, birth date, and checksum of a 13-digit CNP."""
    if len(cnp) != 13 or not cnp.isascii() or not cnp.isdecimal() or cnp[0] == "0":
        return False
    county = int(cnp[7:9])
    if not (1 <= county <= 52 or county == 70):
        return False
    # Prefixes 7–9 do not encode a century. Use 2000 to allow a possible leap day.
    century = CNP_CENTURIES.get(cnp[0], 2000)
    try:
        date(century + int(cnp[1:3]), int(cnp[3:5]), int(cnp[5:7]))
    except ValueError:
        return False
    checksum = sum(int(d) * w for d, w in zip(cnp[:12], CNP_WEIGHTS)) % 11
    checksum = 1 if checksum == 10 else checksum
    return checksum == int(cnp[12])


class RomanianCnpRecognizer(PatternRecognizer):
    """Detects Romanian CNPs (13 digits) and keeps only checksum-valid ones."""

    PATTERNS: ClassVar[list[Pattern]] = [
        Pattern("cnp-13-digits", r"\b[1-9][0-9]{12}\b", 0.4),
        Pattern("cnp-split-fields", r"\b[1-9](?:[ \t-]?[0-9]{2}){4}[ \t-]?[0-9]{3}[ \t-]?[0-9]\b", 0.4),
    ]
    CONTEXT: ClassVar[list[str]] = ["cnp", "cod numeric personal"]

    def __init__(self, **kwargs):
        super().__init__(
            supported_entity="CNP_RO",
            supported_language="ro",
            patterns=self.PATTERNS,
            context=self.CONTEXT,
            name="RO CNP Recognizer",
            **kwargs,
        )

    def validate_result(self, pattern_text: str) -> bool:
        return cnp_checksum_valid(pattern_text.translate(str.maketrans("", "", " \t-")))


class Card16Recognizer(PatternRecognizer):
    """16-digit numbers grouped in fours (health-card style identifiers)."""

    PATTERNS: ClassVar[list[Pattern]] = [
        Pattern("card-16-grouped", r"\b[0-9]{4}(?:[ \t\u00a0-]+[0-9]{4}){3}\b", 0.4),
    ]
    CONTEXT: ClassVar[list[str]] = ["card", "sănătate"]

    def __init__(self, **kwargs):
        super().__init__(
            supported_entity="RO_CARD16",
            supported_language="ro",
            patterns=self.PATTERNS,
            context=self.CONTEXT,
            name="RO Card16 Recognizer",
            **kwargs,
        )


class OfflineEmailRecognizer(EmailRecognizer):
    """Validate email domains using the bundled suffix list."""

    _extract = tldextract.TLDExtract(cache_dir=None, suffix_list_urls=())

    def validate_result(self, pattern_text: str) -> bool:
        return bool(self._extract(pattern_text).fqdn)


# ---------------------------------------------------------------------------
# Analyzer setup
# ---------------------------------------------------------------------------

# Map the Romanian spaCy model's labels to Presidio entity types.
NER_LABEL_MAPPING = {
    "PERSON": "PERSON",
    "LOC": "LOCATION",
    "GPE": "LOCATION",
    "FACILITY": "LOCATION",
    "ORGANIZATION": "ORGANIZATION",
    "NAT_REL_POL": "NRP",
    "DATETIME": "DATE_TIME",
    "MONEY": "MONEY",
    "NUMERIC_VALUE": "NUMBER",
    "QUANTITY": "NUMBER",
    "ORDINAL": "ORDINAL",
    "EVENT": "EVENT",
    "PRODUCT": "PRODUCT",
    "LANGUAGE": "LANGUAGE",
    "WORK_OF_ART": "WORK_OF_ART",
}
NER_ENTITY_TYPES = frozenset(SpacyRecognizer.ENTITIES)
CLINICAL_MEASUREMENT = re.compile(
    r"[0-9]+(?:[.,][0-9]+)?[ \t]*(?:mg(?:/dl)?|[µμ]g|ml|mmhg)", re.IGNORECASE
)


def build_analyzer() -> AnalyzerEngine:
    if not spacy.util.is_package(MODEL_NAME):
        raise RuntimeError(f"Romanian model is missing. Install it with: python -m spacy download {MODEL_NAME}")

    configuration = {
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": "ro", "model_name": MODEL_NAME}],
        "ner_model_configuration": {
            "model_to_presidio_entity_mapping": NER_LABEL_MAPPING,
            "labels_to_ignore": ["PERIOD"],
            "default_score": 0.85,
        },
    }
    nlp_engine = NlpEngineProvider(nlp_configuration=configuration).create_engine()

    # GOTCHA: build the registry with supported_languages, and add SpacyRecognizer
    # explicitly. If the registry has any recognizer but no SpacyRecognizer,
    # Presidio skips the default auto-load and NER returns nothing.
    registry = RecognizerRegistry(supported_languages=["ro"])
    registry.add_recognizer(SpacyRecognizer(supported_language="ro"))
    registry.add_recognizer(OfflineEmailRecognizer(supported_language="ro"))
    registry.add_recognizer(
        PhoneRecognizer(supported_language="ro", supported_regions=["RO"],
                        context=["telefon", "tel"])
    )
    registry.add_recognizer(IbanRecognizer(supported_language="ro"))
    registry.add_recognizer(RomanianCnpRecognizer())
    registry.add_recognizer(Card16Recognizer())
    registry.add_recognizer(PatternRecognizer(
        supported_entity="RO_INSURANCE_FILE",
        supported_language="ro",
        patterns=[Pattern("insurance-file", r"\bFA[ \t]*[0-9]{2}[ \t]*/[ \t]*[0-9]{6}\b", 0.85)],
    ))
    registry.add_recognizer(PatternRecognizer(
        supported_entity="RO_ADDRESS",
        supported_language="ro",
        patterns=[
            Pattern(
                "labeled-address",
                r"^[ \t]*(?:adres[ăa](?:[ \t]+de[ \t]+domiciliu)?|domiciliul?)"
                r"(?:[ \t]+pacient(?:ului|ei)?)?[ \t]*:[ \t]*\K\S(?:[^\r\n]*[^\s])?",
                0.85,
            ),
            Pattern(
                "street-and-number",
                r"^[ \t]*\K(?:str(?:ada)?\.?|b-?d(?:-?ul)?\.?|bulevardul|calea|aleea|[șşs]os(?:eaua)?\.?)"
                r"[ \t]+\S[^\r\n]*?\bnr\.?[ \t]*[0-9](?:[^\r\n]*[^\s])?",
                0.85,
            ),
        ],
    ))

    return AnalyzerEngine(nlp_engine=nlp_engine, registry=registry,
                          supported_languages=["ro"])


def anonymize_text(analyzer: AnalyzerEngine, text: str):
    """Return redacted text and replacement spans, including the original values."""
    results = analyzer.analyze(text=text, language="ro")
    # Redact the entire union of overlapping detections so no detected fragment survives.
    # Prefer a format-based label over a spaCy guess when they describe the same span.
    spans = []
    for result in sorted(results, key=lambda item: (item.start, item.end, item.entity_type)):
        value = text[result.start:result.end]
        if result.entity_type == "DATE_TIME" and CLINICAL_MEASUREMENT.fullmatch(value.strip()):
            continue
        if not spans or result.start >= spans[-1][1]:
            spans.append((result.start, result.end, result))
            continue

        start, end, strongest = spans[-1]
        strongest = max((strongest, result), key=lambda item: (
            item.entity_type not in NER_ENTITY_TYPES, item.end - item.start, item.score,
        ))
        spans[-1] = (start, max(end, result.end), strongest)

    placeholders = {}
    counts = Counter()
    entities = []
    parts = []
    cursor = 0
    for start, end, result in spans:
        value = text[start:end]
        entity_type = result.entity_type
        key = (entity_type, value)
        if key not in placeholders:
            counts[entity_type] += 1
            placeholders[key] = f"<{entity_type}_{counts[entity_type]}>"
        placeholder = placeholders[key]
        line_breaks = "".join(re.findall(r"\r\n|\r|\n", value))
        parts.extend((text[cursor:start], placeholder, line_breaks))
        entities.append({"text": value, "type": entity_type, "start": start, "end": end,
                         "score": round(result.score, 2), "placeholder": placeholder})
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts), entities


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def write_output(path: pathlib.Path, content: str) -> None:
    """Publish a complete file in one step after the write succeeds."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent,
                                delete=False) as output:
            temporary_path = pathlib.Path(output.name)
            output.write(content)
        temporary_path.replace(path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Anonymize Romanian text (names, CNP, phones, emails, IDs).")
    parser.add_argument("input", help="a .txt file or a folder with .txt files")
    parser.add_argument("-o", "--output", help="output file or folder (default: stdout)")
    parser.add_argument("--json", action="store_true",
                        help="save replacement details next to the output, without original values")
    parser.add_argument("--include-original", action="store_true",
                        help="include sensitive original values in the JSON report (requires --json)")
    args = parser.parse_args()
    if args.include_original and not args.json:
        parser.error("--include-original requires --json")
    if args.json and not args.output:
        parser.error("--json requires --output")

    in_path = pathlib.Path(args.input)
    batch = in_path.is_dir()
    files = sorted(path for path in in_path.glob("*.txt") if path.is_file()) if batch else [in_path]
    if not files:
        parser.error(f"No .txt files found in {in_path}")
    if not batch and not in_path.is_file():
        parser.error(f"Input file does not exist: {in_path}")

    out_path = pathlib.Path(args.output) if args.output else None
    output_is_dir = out_path is not None and (batch or out_path.is_dir())
    if output_is_dir and out_path.exists() and not out_path.is_dir():
        parser.error("A folder of inputs needs a folder for the output")
    targets = [out_path / path.name if output_is_dir else out_path for path in files]
    reports = [target.with_name(f"{target.stem}_entities.json") if args.json else None
               for target in targets]

    try:
        source_paths = {path.resolve() for path in files}
        source_ids = {(stat.st_dev, stat.st_ino) for stat in (path.stat() for path in files)}
        planned_paths = set()
        for path in (*targets, *reports):
            if path is None:
                continue
            resolved = path.resolve()
            if resolved in source_paths:
                parser.error(f"Output would overwrite an input file: {path}")
            if path.exists():
                stat = path.stat()
                if (stat.st_dev, stat.st_ino) in source_ids:
                    parser.error(f"Output would overwrite an input file: {path}")
                if not path.is_file():
                    parser.error(f"Output must be a regular file: {path}")
            if resolved in planned_paths:
                parser.error(f"Two outputs would use the same path: {path}")
            planned_paths.add(resolved)

        print(f"Loading model ({MODEL_NAME})...", file=sys.stderr)
        analyzer = build_analyzer()

        for path, target, report in zip(files, targets, reports):
            with path.open(encoding="utf-8-sig", newline="") as source:
                anonymized, entities = anonymize_text(analyzer, source.read())
            if target is None:
                sys.stdout.write(anonymized)
                if not anonymized.endswith("\n"):
                    sys.stdout.write("\n")
            else:
                write_output(target, anonymized)
            if report is not None:
                if not args.include_original:
                    entities = [{key: value for key, value in entity.items() if key != "text"}
                                for entity in entities]
                write_output(report, json.dumps(entities, ensure_ascii=False, indent=2) + "\n")
            print(f"[{path.name}] {len(entities)} replacements", file=sys.stderr)
    except (OSError, RuntimeError, UnicodeError, ValueError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
