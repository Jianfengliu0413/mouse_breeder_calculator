# -*- coding: utf-8 -*-
"""Read a demand table from a pasted block or an uploaded file.

The Streamlit data editor only pastes into a single cell, so the app offers
two other routes:

  * paste a block copied from Excel (tab-separated),
  * upload CSV / TSV / Excel.

Both go through this module: read -> detect columns -> normalise values.
Column names and value formats are guesses, so the UI lets the user override
the mapping before anything is applied.
"""

import io
import re
from datetime import date, datetime

import pandas as pd

# header aliases, best first
ALIASES = {
    "cohort": ["cohort", "cohort name", "group", "group name", "batch", "label",
               "experiment", "name", "id"],
    "month": ["surgery month", "surgery date", "month", "date", "surgery",
              "planned surgery", "start", "start month"],
    "animals": ["animals needed", "target animals", "animals", "animal", "target",
                "mice", "number", "count", "quantity", "qty", "n"],
}

GERMAN_MONTHS = {
    "jänner": "january", "januar": "january", "feber": "february", "februar": "february",
    "märz": "march", "maerz": "march", "mai": "may", "juni": "june", "juli": "july",
    "oktober": "october", "dezember": "december",
}

DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d",
                "%d %b %Y", "%d %B %Y", "%b %Y", "%B %Y", "%Y-%m")


def _norm(value) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(value).lower()).strip()


def read_table(source, filename: str, has_header: bool = True) -> pd.DataFrame:
    """Read CSV / TSV / Excel from a path, bytes, file-like object or text."""
    name = (filename or "").lower()
    header = 0 if has_header else None

    if name.endswith((".xlsx", ".xlsm", ".xls")):
        df = pd.read_excel(source, header=header, engine="openpyxl" if name.endswith(("xlsx", "xlsm")) else None)
    elif isinstance(source, str):
        df = pd.read_csv(io.StringIO(source), sep=None, engine="python", header=header)
    else:
        df = pd.read_csv(source, sep=None, engine="python", header=header)

    df.columns = [str(c).strip() for c in df.columns]
    return df.dropna(how="all").reset_index(drop=True)


def parse_month(value):
    """Return the first day of the month, or None."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (pd.Timestamp, datetime, date)):
        return date(value.year, value.month, 1)

    if isinstance(value, (int, float)):
        # Excel serial date (1900 date system)
        if 20000 <= float(value) <= 80000:
            ts = pd.to_datetime(float(value), unit="D", origin="1899-12-30")
            return date(ts.year, ts.month, 1)
        return None

    text = str(value).strip()
    if not text:
        return None

    # dates that arrived as text: Excel serial (46388) or YYYYMMDD (20270901)
    if re.fullmatch(r"\d{5}", text) and 20000 <= int(text) <= 80000:
        ts = pd.to_datetime(int(text), unit="D", origin="1899-12-30")
        return date(ts.year, ts.month, 1)
    if re.fullmatch(r"\d{8}", text):
        try:
            ts = datetime.strptime(text, "%Y%m%d")
            return date(ts.year, ts.month, 1)
        except ValueError:
            pass

    low = text.lower()
    for de, en in GERMAN_MONTHS.items():
        low = low.replace(de, en)
    low = re.sub(r"\s+", " ", low)

    for fmt in DATE_FORMATS:
        try:
            ts = datetime.strptime(low, fmt)
            return date(ts.year, ts.month, 1)
        except ValueError:
            continue

    try:
        ts = pd.to_datetime(low, dayfirst=True, errors="raise")
        if pd.isna(ts):
            return None
        return date(ts.year, ts.month, 1)
    except Exception:
        return None


def parse_count(value):
    """Return a non-negative int, or None."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        n = int(round(float(value)))
        return n if n >= 0 else None

    text = str(value).strip().replace(" ", "").replace(",", "")
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        return None
    n = int(round(float(text)))
    return n if n >= 0 else None


def _header_score(column, aliases) -> int:
    name = _norm(column)
    best = 0
    for rank, alias in enumerate(aliases):
        if name == alias:
            best = max(best, 200 - rank)
        elif alias in name:
            best = max(best, 100 - rank)
    return best


def _fraction(series, parser) -> float:
    values = [v for v in series.dropna().tolist() if str(v).strip()][:25]
    if not values:
        return 0.0
    return sum(parser(v) is not None for v in values) / len(values)


def detect_columns(df: pd.DataFrame) -> dict:
    """Guess which column is the cohort, the month and the animal count."""
    if df.empty or len(df.columns) == 0:
        return {"cohort": None, "month": None, "animals": None}

    columns = list(df.columns)
    header = {field: {c: _header_score(c, aliases) for c in columns}
              for field, aliases in ALIASES.items()}
    date_frac = {c: _fraction(df[c], parse_month) for c in columns}
    num_frac = {c: _fraction(df[c], parse_count) for c in columns}

    month = max(columns, key=lambda c: (header["month"][c], date_frac[c]))
    if header["month"][month] == 0 and date_frac[month] < 0.6:
        month = None

    candidates = [c for c in columns if c != month]
    animals = max(candidates, key=lambda c: (header["animals"][c], num_frac[c])) if candidates else None
    if animals is not None and header["animals"][animals] == 0 and num_frac[animals] < 0.6:
        animals = None

    remaining = [c for c in columns if c not in (month, animals)]
    cohort = max(remaining, key=lambda c: header["cohort"][c]) if remaining else None
    if cohort is not None and header["cohort"][cohort] == 0 and len(remaining) > 1:
        # no header hint: use the first text-like column
        text_like = [c for c in remaining if date_frac[c] < 0.6 and num_frac[c] < 0.6]
        cohort = text_like[0] if text_like else remaining[0]

    return {"cohort": cohort, "month": month, "animals": animals}


def parse_demand(df: pd.DataFrame, mapping: dict):
    """Return (normalised demand, errors).

    mapping: {"cohort": column, "month": column, "animals": column}
    """
    errors = []
    rows = []
    for index, row in df.iterrows():
        line = index + 2  # header is line 1
        cohort = row.get(mapping["cohort"]) if mapping.get("cohort") else None
        month = parse_month(row.get(mapping["month"])) if mapping.get("month") else None
        animals = parse_count(row.get(mapping["animals"])) if mapping.get("animals") else None

        if pd.isna(cohort) or not str(cohort).strip():
            errors.append(f"line {line}: no cohort name")
            continue
        if month is None:
            errors.append(f"line {line}: cannot read the surgery month")
            continue
        if animals is None:
            errors.append(f"line {line}: cannot read the animal count")
            continue
        rows.append({"Cohort": str(cohort).strip(), "Surgery month": month,
                     "Animals needed": animals})

    demand = pd.DataFrame(rows, columns=["Cohort", "Surgery month", "Animals needed"])
    return demand, errors


def merge_demand(current: pd.DataFrame, new: pd.DataFrame, mode: str) -> pd.DataFrame:
    """Replace or append; duplicates on cohort + month keep the new value."""
    base = new.copy() if mode == "replace" else pd.concat([current, new], ignore_index=True)
    if base.empty:
        return base
    # the editor returns Timestamps, the parser returns dates: make them one type
    base["Surgery month"] = pd.to_datetime(base["Surgery month"], errors="coerce").dt.date
    base["Animals needed"] = pd.to_numeric(base["Animals needed"], errors="coerce").fillna(0).astype(int)
    return (base.drop_duplicates(subset=["Cohort", "Surgery month"], keep="last")
                .sort_values(["Surgery month", "Cohort"])
                .reset_index(drop=True))
