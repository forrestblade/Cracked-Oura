import pandas as pd
import logging
from typing import Sequence
from backend.src.models import Readiness, Resilience
from backend.src.ingestion.base import IngestionBase

logger = logging.getLogger("ReadinessProcessor")


class ReadinessProcessor(IngestionBase):
    def process_readiness(self, df: pd.DataFrame, keep: Sequence[str] = ()):
        """Upserts df's rows on day. A stored day keeps its keep columns:
        those of a merged file this import gave no rows."""
        records = []
        days = self._date_values(df, "day")
        # A day given twice keeps its last row, on the parsed day: on the
        # raw text, rows without a day collapsed into one uncounted.
        last = self._last_of_its_day(days)
        for row, day_val, is_last in zip(self._rows(df), days, last):
            if not day_val:
                self._skip()
                continue
            if not is_last:
                continue

            contributors = self._parse_json_col(row.get("contributors")) or {}

            rec = self._record(
                Readiness,
                id=self._row_id(row),
                day=day_val,
                score=self._parse_int(row.get("score")),
                temperature_deviation=self._parse_float(
                    row.get("temperature_deviation")
                ),
                temperature_trend_deviation=self._parse_float(
                    row.get("temperature_trend_deviation")
                ),
                contributors=contributors,
                # Merged fields from dailystress.csv
                stress_high=self._parse_int(row.get("stress_high")),
                recovery_high=self._parse_int(row.get("recovery_high")),
                day_summary=row.get("day_summary"),
            )
            records.append(rec)

        self._upsert(Readiness, records, ["day"], keep=keep)

    def process_resilience(self, df: pd.DataFrame):
        records = []
        days = self._date_values(df, "day")
        for row, day_val in zip(self._rows(df), days):
            try:
                if not day_val:
                    self._skip()
                    continue

                contributors = self._parse_json_col(row.get("contributors"))

                rec = self._record(
                    Resilience,
                    id=self._row_id(row),
                    day=day_val,
                    level=row.get("level"),
                    # Flattened contributors
                    sleep_recovery=(
                        float(contributors.get("sleep_recovery"))
                        if contributors
                        and contributors.get("sleep_recovery") is not None
                        else None
                    ),
                    daytime_recovery=(
                        float(contributors.get("daytime_recovery"))
                        if contributors
                        and contributors.get("daytime_recovery") is not None
                        else None
                    ),
                    stress=(
                        float(contributors.get("stress"))
                        if contributors and contributors.get("stress") is not None
                        else None
                    ),
                )
                records.append(rec)
            except Exception as e:
                logger.error(f"Error parsing daily_resilience row: {e}")
                self._skip()
                continue

        self._upsert(Resilience, records, ["day"])
