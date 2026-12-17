import pandas as pd
import uuid
import logging
from datetime import datetime
from backend.src.models import Activity, Workout, Meditation
from backend.src.ingestion.base import IngestionBase

logger = logging.getLogger("ActivityProcessor")


class ActivityProcessor(IngestionBase):
    def process_activity(self, df: pd.DataFrame):
        records = []
        days = self._date_values(df, "day")
        stamps = self._datetime_values(df, "timestamp")
        # Fallback for when day might be missing but timestamp exists
        days = [d if d or not ts else ts.date() for d, ts in zip(days, stamps)]
        # A day given twice keeps its last row. On the parsed day, after
        # the fallback: on the raw text, rows without a day collapsed into
        # one before they were rescued or counted.
        last = self._last_of_its_day(days)
        for index, row, day_val, is_last in zip(df.index, self._rows(df), days, last):
            if not day_val:
                self._skip()
                continue
            if not is_last:
                continue

            try:
                contributors = self._parse_json_col(row.get("contributors")) or {}

                # Start time for daily sequences is midnight
                day_start = datetime.combine(day_val, datetime.min.time())

                rec = self._record(
                    Activity,
                    id=self._row_id(row),
                    day=day_val,
                    score=self._parse_int(row.get("score")),
                    steps=self._parse_int(row.get("steps")),
                    total_calories=self._parse_int(row.get("total_calories")),
                    active_calories=self._parse_int(row.get("active_calories")),
                    average_met=self._parse_float(row.get("average_met_minutes")),
                    equivalent_walking_distance=self._parse_int(
                        row.get("equivalent_walking_distance")
                    ),
                    contributors=contributors,
                    # Converted sequences
                    class_5_min=self._parse_sequence_to_timestamped_list(
                        row.get("class_5_min"), day_start, 300
                    ),
                    met=self._parse_sequence_to_timestamped_list(
                        row.get("met"), day_start, 60
                    ),
                    # Detailed Stats
                    high_activity_met_minutes=self._parse_int(
                        row.get("high_activity_met_minutes")
                    ),
                    high_activity_time=self._parse_int(row.get("high_activity_time")),
                    inactivity_alerts=self._parse_int(row.get("inactivity_alerts")),
                    low_activity_met_minutes=self._parse_int(
                        row.get("low_activity_met_minutes")
                    ),
                    low_activity_time=self._parse_int(row.get("low_activity_time")),
                    medium_activity_met_minutes=self._parse_int(
                        row.get("medium_activity_met_minutes")
                    ),
                    medium_activity_time=self._parse_int(
                        row.get("medium_activity_time")
                    ),
                    meters_to_target=self._parse_int(row.get("meters_to_target")),
                    non_wear_time=self._parse_int(row.get("non_wear_time")),
                    resting_time=self._parse_int(row.get("resting_time")),
                    sedentary_met_minutes=self._parse_int(
                        row.get("sedentary_met_minutes")
                    ),
                    sedentary_time=self._parse_int(row.get("sedentary_time")),
                    target_calories=self._parse_int(row.get("target_calories")),
                    target_meters=self._parse_int(row.get("target_meters")),
                )
                records.append(rec)
            except Exception as e:
                logger.error(f"Error processing activity row {index}: {e}")
                self._skip()
                continue

        # stress comes from daytimestress.csv, which process_stress merges
        # in after this: a stored day keeps its readings, so a
        # daytimestress.csv that fails or is missing blanks none of them.
        self._upsert(Activity, records, ["day"], keep=["stress"])

    def process_workout(self, file_path: str):
        df = self._read_csv_robust(file_path)
        if df is None or df.empty:
            return

        records = []
        for row, day, start, end in zip(
            self._rows(df),
            self._date_values(df, "day"),
            self._datetime_values(df, "start_datetime"),
            self._datetime_values(df, "end_datetime"),
        ):
            try:
                day = day or self._day_of(start)
                if day is None:
                    self._skip()
                    continue
                workout = self._record(
                    Workout,
                    id=self._row_id(row),
                    day=day,
                    start_time=start,
                    end_time=end,
                    activity=row.get("activity"),
                    calories=self._parse_float(row.get("calories")),
                    distance=self._parse_float(row.get("distance")),
                    intensity=row.get("intensity"),
                    label=row.get("label"),
                    source=row.get("source"),
                )
                records.append(workout)
            except Exception as e:
                logger.error(f"Error parsing workout row: {e}")
                self._skip()
                continue

        self._upsert(Workout, records, ["id"])

    def process_meditation(self, file_path: str):
        df = self._read_csv_robust(file_path)
        if df is None or df.empty:
            return

        records = []
        for row, day, start, end in zip(
            self._rows(df),
            self._date_values(df, "day"),
            self._datetime_values(df, "start_datetime"),
            self._datetime_values(df, "end_datetime"),
        ):
            try:
                day = day or self._day_of(start)
                if day is None:
                    self._skip()
                    continue
                session = self._record(
                    Meditation,
                    id=self._row_id(row),
                    day=day,
                    start_time=start,
                    end_time=end,
                    type=row.get("type"),
                    mood=row.get("mood"),
                )
                records.append(session)
            except Exception as e:
                logger.error(f"Error parsing session row: {e}")
                self._skip()
                continue

        self._upsert(Meditation, records, ["id"])

    def _day_of(self, start):
        """The day of a workout or session with a blank day column: the
        date of its start in the start's own UTC offset, the wearer's
        local date. day is NOT NULL, so a row with neither is left out."""
        return start.date() if start else None

    def process_stress(self, df: pd.DataFrame):
        """Merges daytime stress data into the Activity table."""
        logger.info(f"Merging {len(df)} stress records into Activity...")

        # Not pd.to_datetime on the column: it raised on mixed UTC offsets (a
        # file spanning a DST change) and on one bad value.
        df = df.copy()
        df["timestamp"] = pd.Series(
            self._datetime_values(df, "timestamp"), index=df.index, dtype=object
        )
        kept = df["timestamp"].notna()
        self._skip(int((~kept).sum()))
        df = df[kept]
        if df.empty:
            return
        df["day"] = df["timestamp"].map(lambda ts: ts.date())

        grouped = df.groupby("day")

        for day, group in grouped:
            # Convert group to list of dicts for the JSON column
            stress_list = [
                {
                    "timestamp": ts.isoformat(),
                    "stress": self._parse_int(stress),
                    "recovery": self._parse_int(recovery),
                }
                for ts, stress, recovery in zip(
                    group["timestamp"].tolist(),
                    self._column(group, "stress_value"),
                    self._column(group, "recovery_value"),
                )
            ]

            # Upsert specifically into Activity
            # Note: We query directly to update just this column to avoid wiping others
            # This logic mimics the previous one but we should ideally support partial updates in _upsert
            # For now, we fetch-and-update
            existing = self.session.query(Activity).filter(Activity.day == day).first()
            if existing:
                existing.stress = stress_list
            else:
                # Create placeholder if missing
                rec = Activity(day=day, stress=stress_list, id=str(uuid.uuid4()))
                self.session.add(rec)

        try:
            self.session.commit()
        except Exception as e:
            self.session.rollback()
            logger.error(f"Error merging stress data: {e}")
            raise
