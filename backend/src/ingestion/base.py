import numpy as np
import pandas as pd
import json
import uuid
import os
import re
import logging
from datetime import datetime, date, timedelta
from typing import Iterator, List, Any, Type, Optional, Sequence
from sqlalchemy.orm import Session
from sqlalchemy.dialects.sqlite import insert
from backend.src.models import Base

# Configure Logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("IngestionBase")

# The UTC offset at the end of an ISO 8601 time (after the T or space).
_OFFSET = re.compile(r"[T ].*?(Z|[+-]\d{2}:?\d{2})$")



def _offset_of(key: str) -> Optional[timedelta]:
    """The UTC offset an _OFFSET match stands for; None for "" (no offset)."""
    if not key:
        return None
    if key == "Z":
        return timedelta(0)
    digits = key[1:].replace(":", "")
    minutes = int(digits[:2]) * 60 + int(digits[2:])
    return timedelta(minutes=-minutes if key[0] == "-" else minutes)


# pandas 3 (and 2 with future.infer_string) makes a row of strings and
# blanks a str Series, which turns None into NaN; older pandas keeps None.
_ROW_NONE = pd.Series(np.array(["a", None], dtype=object)).tolist()[1]


def _as_date(ts) -> Optional[date]:
    """ts.date(), or None for NaT and for a year Python's date cannot hold
    (pandas 3 reads "-4" and "0000-01-01" as years -4 and 0)."""
    if pd.isna(ts):
        return None
    try:
        return ts.date()
    except (ValueError, NotImplementedError, OverflowError):
        return None


def _as_datetime(ts) -> Optional[datetime]:
    """ts.to_pydatetime(), or None for NaT and for a year Python's datetime
    cannot hold."""
    if pd.isna(ts):
        return None
    try:
        return ts.to_pydatetime()
    except (ValueError, NotImplementedError, OverflowError):
        return None


# SQLite's INTEGER range.
_INT_MIN, _INT_MAX = -(2**63), 2**63 - 1


class _Row(dict):
    """One row as DataFrame.iterrows gives it, without building a Series:
    get and [] by column, tolist() in column order."""

    __slots__ = ()

    def tolist(self) -> list:
        return list(self.values())


class IngestionBase:
    """
    Base class for Oura Data Ingestion.
    Provides robust CSV reading (handling bad quotes/mismatched columns) and batch upserting for SQLite.
    """

    def __init__(self, session: Session):
        self.session = session
        # Rows a processor left out (a required value blank or unreadable),
        # so the import can say how many.
        self.skipped_rows = 0

    def _skip(self, n: int = 1) -> None:
        """Count n rows left out of the import."""
        self.skipped_rows += n

    def _read_csv_robust(self, file_path: str) -> Optional[pd.DataFrame]:
        """Reads CSV handling Oura's sometimes malformed quoting and mismatched column counts."""
        if not os.path.exists(file_path):
            return None

        with open(file_path, "r", encoding="utf-8-sig") as f:
            lines = f.readlines()

        if not lines:
            return None

        # Parse header
        header = lines[0].strip().split(";")
        raw_data_lines = lines[1:]

        # Heuristic for specific Oura files known to have column alignment issues
        if (
            "dailyactivity.csv" in file_path.lower()
            or "sleepmodel.csv" in file_path.lower()
        ):
            # Check for column mismatch in first data row
            if raw_data_lines and len(header) > len(raw_data_lines[0].split(";")):
                # Data is often aligned to the end (missing start columns)
                offset = len(header) - len(raw_data_lines[0].split(";"))

                new_rows = []
                misfits = 0
                for line in raw_data_lines:
                    line = line.strip()
                    if not line:
                        continue

                    # Remove wrapping quotes
                    if line.startswith('"') and line.endswith('"'):
                        line = line[1:-1]

                    # Optional: padded with None here and below.
                    parts: List[Optional[str]] = list(line.split(";"))
                    if len(parts) + offset <= len(header):
                        # Pad missing start columns with None, and a
                        # shorter row at the end too: pandas 3 warns a
                        # ragged list will raise in pandas 4.
                        tail = len(header) - offset - len(parts)
                        new_rows.append([None] * offset + parts + [None] * tail)
                    elif len(parts) == len(header):
                        # A whole row: nothing is missing.
                        new_rows.append(parts)
                    else:
                        # Which columns it lacks is not known: shifted,
                        # it raised and failed the whole file.
                        misfits += 1

                if misfits > len(new_rows):
                    # The shift is the first row's: a first row cut short
                    # makes every normal row a misfit. Fail the file, as
                    # before, rather than store almost nothing.
                    raise ValueError(
                        f"{misfits} of {misfits + len(new_rows)} rows do not fit "
                        f"the first row's {len(header) - offset} of "
                        f"{len(header)} columns; the first row may be cut short"
                    )
                self._skip(misfits)

                df = pd.DataFrame(new_rows, columns=header)
                self._clean_dataframe(df)
                return df

        # Standard processing for other files
        data = []
        for line in raw_data_lines:
            line = line.strip()
            if not line:
                continue

            if line.startswith('"') and line.endswith('"'):
                line = line[1:-1]

            parts = list(line.split(";"))

            # Auto-generate ID if missing but header expects it: from the
            # line itself, so a re-import gives the row the same id.
            if len(parts) == len(header) - 1 and header[0] == "id":
                parts.insert(0, str(uuid.uuid5(uuid.NAMESPACE_OID, line)))

            # Handle trailing empty columns
            if len(parts) < len(header):
                parts += [None] * (len(header) - len(parts))

            # Truncate extra columns
            if len(parts) > len(header):
                parts = parts[: len(header)]

            data.append(parts)

        df = pd.DataFrame(data, columns=header)
        self._clean_dataframe(df)
        return df

    def _clean_dataframe(self, df: pd.DataFrame):
        """Standardizes dataframe values (stripping extra quotes)."""
        for col in df.columns:
            df[col] = df[col].apply(lambda x: x.strip('"') if isinstance(x, str) else x)

    def _upsert(
        self,
        model: Type[Base],
        data: List[Any],
        index_elements: List[str],
        keep: Sequence[str] = (),
    ):
        """
        Generic SQLite upsert (INSERT ... ON CONFLICT DO UPDATE), one row per
        execution (executemany), committed. A single multi-row INSERT binds a
        variable per column per row and fails past SQLite's limit (32,766 by
        default: 1,261 days of Activity). A row already stored keeps its
        values in the keep columns; a new row gets what data gives.
        """
        if not data:
            return
        self._in_one_transaction(model, data, index_elements, len(data), keep)

    def _batch_upsert(
        self,
        model: Type[Base],
        data: List[Any],
        index_elements: List[str],
        batch_size=1000,
    ):
        """_upsert in batches, with a log line. The batches share one
        transaction: a file goes in whole or not at all, so a file named
        as failed left nothing of itself behind."""
        if not data:
            return
        logger.info(f"Upserting {len(data)} records into {model.__tablename__}...")
        self._in_one_transaction(model, data, index_elements, batch_size)

    def _in_one_transaction(self, model, data, index_elements, batch_size, keep=()):
        """Upserts data batch_size rows an execution, then commits; on any
        error rolls all of it back (no write lock left on the file) and
        raises."""
        try:
            for i in range(0, len(data), batch_size):
                self._execute_upsert(model, data[i : i + batch_size], index_elements, keep)
            self.session.commit()
        except Exception as e:
            self.session.rollback()
            logger.error(f"Error in _upsert for {model.__tablename__}: {e}")
            logger.debug(f"First record sample: {data[0]}")
            raise e

    def _execute_upsert(self, model, data, index_elements, keep=()):
        """The upsert statement for data, run without committing. On a
        conflict it sets every column but the index and keep ones."""
        # Convert ORM objects to dicts if needed
        if isinstance(data[0], model):
            data = [
                {col.name: getattr(obj, col.name) for col in model.__table__.columns}
                for obj in data
            ]

        stmt = insert(model)

        # Columns to update on conflict (all except the index/primary key)
        update_dict = {
            col.name: col
            for col in stmt.excluded
            if col.name not in index_elements and col.name not in keep
        }

        if update_dict:
            stmt = stmt.on_conflict_do_update(
                index_elements=index_elements, set_=update_dict
            )
        else:
            stmt = stmt.on_conflict_do_nothing(index_elements=index_elements)

        self.session.connection().execute(stmt, data)

    def _rows(self, df: pd.DataFrame) -> Iterator[Any]:
        """The rows of df with the values iterrows gives, in order. iterrows
        builds a Series per row, most of the time a long file took. A row
        of strings and blanks (every row of a CSV) is a _Row; anything
        else is still built as a Series, so every value is the one
        iterrows gives."""
        values = df.to_numpy()
        if values.dtype != object or not df.columns.is_unique:
            for _, row in df.iterrows():
                yield row
            return
        cols = list(df.columns)
        for arr in values:
            has_str = False
            for v in arr:
                if type(v) is str:
                    has_str = True
                elif not (v is None or (type(v) is float and v != v)):
                    break
            else:
                if has_str and _ROW_NONE is not None:
                    yield _Row(zip(cols, [_ROW_NONE if v is None else v for v in arr]))
                else:
                    yield _Row(zip(cols, arr))
                continue
            yield pd.Series(arr, index=df.columns)

    def _record(self, model: Type[Base], **values: Any) -> dict:
        """The dict _upsert made of model(**values): every column in table
        order, None where not given. Building the model object first cost
        about as much as the rest of the import."""
        table = model.__table__
        unknown = set(values) - set(table.columns.keys())
        if unknown:
            raise TypeError(f"{model.__name__} has no column {sorted(unknown)}")
        return {c.name: values.get(c.name) for c in table.columns}

    def _column(self, df: pd.DataFrame, col: str) -> list:
        """df[col] as a list, or Nones when there is no such column (what
        row.get(col) gives)."""
        return df[col].tolist() if col in df.columns else [None] * len(df)

    # --- Parsing Helpers ---

    def _row_id(self, row) -> str:
        """The row's id, or, when it is blank, one derived from the row's
        values: distinct per row and the same on every re-import."""
        val = row.get("id")
        if val is not None and not (isinstance(val, float) and pd.isna(val)):
            text = str(val).strip()
            if text and text.lower() != "nan":
                return text
        content = "|".join("" if v is None else str(v) for v in row.tolist())
        return str(uuid.uuid5(uuid.NAMESPACE_OID, content))

    def _text(self, val):
        """val, or None when the cell is blank: None, or the NaN pandas 3
        puts in a row cut short (NaN is truthy, so `or ""` kept it)."""
        if val is None or (isinstance(val, float) and val != val):
            return None
        return val

    def _parse_json_col(self, val):
        if pd.isna(val) or val == "" or val == "null":
            return None
        if isinstance(val, str):
            try:
                # Handle CSV double-quote escaping
                val = val.replace('""', '"')
                if val.startswith('"') and val.endswith('"'):
                    val = val[1:-1]
                return json.loads(val)
            except json.JSONDecodeError:
                return None
        return val

    def _parse_datetime(self, val):
        if pd.isna(val) or val == "":
            return None
        if isinstance(val, str):
            val = val.replace('"', "")
        try:
            ts = pd.to_datetime(val, format="ISO8601")
        except Exception:
            return None
        # "nan" and "NaT" parse as NaT, which no DateTime column can store.
        return _as_datetime(ts)

    def _parse_date(self, val):
        if pd.isna(val) or val == "":
            return None
        if isinstance(val, date):
            return val
        if isinstance(val, str):
            val = val.replace('"', "")
        try:
            ts = pd.to_datetime(val)
        except Exception:
            return None
        return _as_date(ts)

    # Column versions of _parse_date and _parse_datetime. pd.to_datetime per
    # value costs up to a millisecond (with format guessing), so a long
    # history took seconds per file. These parse the common forms a
    # column at a time and hand anything that does not parse to the
    # per-value parser, so every result is the one it would give.

    @staticmethod
    def _last_of_its_day(days: Sequence[Optional[date]]) -> List[bool]:
        """For each row, whether it is the last one of its parsed day: the
        one a day given twice keeps. A row without a day is True, so it is
        still skipped and counted, never dropped quietly."""
        last = {d: i for i, d in enumerate(days) if d}
        return [not d or last[d] == i for i, d in enumerate(days)]

    def _date_values(self, df: pd.DataFrame, col: str) -> List[Optional[date]]:
        """_parse_date of each value of df[col], in row order."""
        if col not in df.columns:
            return [None] * len(df)
        values = df[col].tolist()
        text = pd.Series(
            [v.replace('"', "") if isinstance(v, str) else None for v in values],
            dtype=object,
        )
        parsed = pd.to_datetime(text, format="%Y-%m-%d", errors="coerce")
        out = []
        for v, ts in zip(values, parsed):
            day = _as_date(ts)
            out.append(self._parse_date(v) if day is None else day)
        return out

    def _datetime_values(
        self, df: pd.DataFrame, col: str
    ) -> List[Optional[datetime]]:
        """_parse_datetime of each value of df[col], in row order. Values are
        parsed in groups that share a UTC offset: one call over a column
        that spans a DST change raises on the mixed offsets. A value whose
        result does not carry its group's offset is parsed on its own, so
        the answer does not hang on how a pandas version treats a group."""
        if col not in df.columns:
            return [None] * len(df)
        values = df[col].tolist()
        out: List[Optional[datetime]] = [None] * len(values)
        groups: dict = {}
        rest = []
        for i, v in enumerate(values):
            if isinstance(v, str) and v.replace('"', ""):
                text = v.replace('"', "")
                m = _OFFSET.search(text)
                groups.setdefault(m.group(1) if m else "", []).append((i, text))
            else:
                rest.append(i)
        for key, members in groups.items():
            offset = _offset_of(key)
            texts = pd.Series([t for _, t in members], dtype=object)
            parsed: List[Any]
            try:
                column = pd.to_datetime(texts, format="ISO8601", errors="coerce")
                # Object dtype: pandas 2 met offsets that differ and gave
                # one Timestamp each, years 1 and 1500 too, which it
                # refuses for a single value. Trust only a datetime64 column.
                if not pd.api.types.is_datetime64_any_dtype(column):
                    raise ValueError("mixed offsets")
                parsed = list(column)
            except Exception:
                parsed = [pd.NaT] * len(members)
            for (i, _), ts in zip(members, parsed):
                # A result without the group's offset is parsed per value:
                # pandas 2 put the first value's offset on the values after
                # it, so a missed offset ("-05", "+02:00 ") reached the
                # naive ones.
                value = _as_datetime(ts)
                if value is None or value.utcoffset() != offset:
                    rest.append(i)
                else:
                    out[i] = value
        for i in rest:
            out[i] = self._parse_datetime(values[i])
        return out

    def _parse_float(self, val):
        """val as a float, or None when it is blank or not a number. NaN
        (a row cut short, under pandas 3) is blank too: SQLite stores it
        as NULL, so it passed every `is None` guard and then failed a NOT
        NULL column."""
        if val is None or val == "":
            return None
        try:
            f = float(val)
        except (ValueError, TypeError):
            return None
        return None if f != f else f

    def _parse_int(self, val):
        """val as an int, or None when it is blank, not a number, or outside
        SQLite's 64-bit INTEGER (which failed the whole file)."""
        if val is None or val == "":
            return None
        try:
            number = int(val)
        except (ValueError, TypeError, OverflowError):
            try:
                # Handle "100.0" strings as 100
                number = int(float(val))
            except (ValueError, TypeError, OverflowError):
                return None
        return number if _INT_MIN <= number <= _INT_MAX else None

    def _parse_sequence_to_timestamped_list(
        self, val, start_time: datetime, interval_seconds: int
    ):
        """
        Robustly parses various sequence formats (JSON, AST, comma-separated)
        into a uniform list of timestamped objects for the frontend.
        """
        # pd.isna on a list returns an array, so check containers first
        if not isinstance(val, (dict, list)) and (pd.isna(val) or val == ""):
            return None

        if isinstance(val, (int, float)):
            val = str(int(val))

        items = None
        if isinstance(val, (dict, list)):
            if isinstance(val, dict) and "items" in val:
                items = val["items"]
            elif isinstance(val, list):
                items = val
        elif isinstance(val, str):
            val_str = val.strip()
            if not val_str:
                return None

            # Handle CSV double-quote escaping (e.g. ""key"" -> "key")
            val_str = val_str.replace('""', '"')
            if val_str.startswith('"') and val_str.endswith('"'):
                val_str = val_str[1:-1]

            # 1. JSON parse
            try:
                parsed = json.loads(val_str)
                if isinstance(parsed, dict) and "items" in parsed:
                    items = parsed["items"]
                elif isinstance(parsed, list):
                    items = parsed
            except json.JSONDecodeError:
                pass

            if items is None:
                # 2. Fallback: AST literal eval (only if it looks like a list)
                try:
                    if val_str.strip().startswith("["):
                        import ast

                        parsed = ast.literal_eval(val_str)
                        if isinstance(parsed, list):
                            items = parsed
                except Exception:
                    pass

            if items is None:
                # 3. Fallback: Split/Clean (Handle digit strings "4422" or comma-separated)
                val_cleaned = val_str.replace('"', "").replace("'", "")
                if "," in val_cleaned:
                    try:
                        items = [
                            float(x.strip())
                            for x in val_cleaned.strip("[]").split(",")
                            if x.strip()
                        ]
                    except Exception:
                        pass
                else:
                    # Hypnogram string case: "4422233"
                    try:
                        items = [int(c) for c in val_cleaned if c.isdigit()]
                    except Exception:
                        pass

        if not items:
            return None

        result = []
        for i, item in enumerate(items):
            ts = start_time + pd.Timedelta(seconds=i * interval_seconds)

            if isinstance(item, dict):
                val_to_store = item.copy()
                val_to_store["timestamp"] = ts.isoformat()
            else:
                val_to_store = {"timestamp": ts.isoformat(), "value": item}
            result.append(val_to_store)

        return result
