import pandas as pd
import logging
from backend.src.models import (
    HeartRate,
    Temperature,
    RingConfiguration,
    Tag,
    CardiovascularAge,
    RingBattery,
)
from backend.src.ingestion.base import IngestionBase

logger = logging.getLogger("CommonProcessor")


class CommonProcessor(IngestionBase):
    def process_heart_rate(self, file_path: str):
        df = self._read_csv_robust(file_path)
        if df is None or df.empty:
            return

        records = []
        stamps = self._datetime_values(df, "timestamp")
        for row, ts in zip(self._rows(df), stamps):
            try:
                bpm = self._parse_int(row.get("bpm"))
                # timestamp is the primary key: one NULL fails the batch
                if bpm is None or ts is None:
                    self._skip()
                    continue
                hr = self._record(
                    HeartRate,
                    timestamp=ts,
                    bpm=bpm,
                    source=self._text(row.get("source")) or "",
                )
                records.append(hr)
            except Exception:
                self._skip()
                continue

        self._batch_upsert(HeartRate, records, ["timestamp"])

    def process_temperature(self, file_path: str):
        df = self._read_csv_robust(file_path)
        if df is None or df.empty:
            return

        records = []
        stamps = self._datetime_values(df, "timestamp")
        for row, ts in zip(self._rows(df), stamps):
            try:
                skin_temp = self._parse_float(row.get("skin_temp"))
                if skin_temp is None or ts is None:
                    self._skip()
                    continue

                temp = self._record(
                    Temperature,
                    timestamp=ts,
                    skin_temp=skin_temp,
                )
                records.append(temp)
            except Exception:
                self._skip()
                continue

        self._batch_upsert(Temperature, records, ["timestamp"])

    def process_ring_battery(self, df: pd.DataFrame):
        records = []
        stamps = self._datetime_values(df, "timestamp")
        for row, ts in zip(self._rows(df), stamps):
            try:
                level = self._parse_int(row.get("level"))
                # level is NOT NULL: one blank failed the whole file
                if ts is None or level is None:
                    self._skip()
                    continue
                batt = self._record(
                    RingBattery,
                    timestamp=ts,
                    level=level,
                    charging=bool(self._parse_int(row.get("charging"))),
                    in_charger=bool(self._parse_int(row.get("in_charger"))),
                )
                records.append(batt)
            except Exception:
                self._skip()

        self._batch_upsert(RingBattery, records, ["timestamp"])

    def process_ring_configuration(self, df: pd.DataFrame):
        records = []
        for row in self._rows(df):
            try:
                conf = self._record(
                    RingConfiguration,
                    id=self._row_id(row),
                    firmware_version=row.get("firmware_version"),
                    size=self._parse_int(row.get("size")),
                    color=row.get("color"),
                    hardware_type=row.get("hardware_type"),
                )
                records.append(conf)
            except Exception:
                self._skip()
                continue
        self._upsert(RingConfiguration, records, ["id"])

    def process_tag(self, df: pd.DataFrame):
        records = []
        for row, start, end in zip(
            self._rows(df),
            self._datetime_values(df, "start_time"),
            self._datetime_values(df, "end_time"),
        ):
            try:
                tag = self._record(
                    Tag,
                    id=self._row_id(row),
                    start_time=start,
                    end_time=end,
                    tag_type_code=row.get("tag_type_code"),
                    comment=row.get("comment"),
                )
                records.append(tag)
            except Exception:
                self._skip()
                continue
        self._upsert(Tag, records, ["id"])

    def process_cardiovascular_age(self, df: pd.DataFrame):
        records = []
        days = self._date_values(df, "day")
        for row, day in zip(self._rows(df), days):
            try:
                # day is the key and NOT NULL: one blank failed the file
                if day is None:
                    self._skip()
                    continue
                rec = self._record(
                    CardiovascularAge,
                    id=self._row_id(row),
                    day=day,
                    vascular_age=self._parse_int(row.get("vascular_age")),
                )
                records.append(rec)
            except Exception:
                self._skip()
                continue
        self._upsert(CardiovascularAge, records, ["day"])
