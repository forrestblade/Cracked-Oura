import os
import zipfile
import tempfile
import logging
import pandas as pd
from sqlalchemy.orm import Session
from backend.src import models
from .base import IngestionBase
from .processors.sleep import SleepProcessor
from .processors.activity import ActivityProcessor
from .processors.readiness import ReadinessProcessor
from .processors.common import CommonProcessor

# Configure Logger
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("OuraParser")


def brief(err: BaseException, limit: int = 200) -> str:
    """err as "Type: message", at most limit characters. Not repr: a
    UnicodeDecodeError's repr holds the bytes it could not decode, which
    are rows of the user's health data."""
    text = f"{type(err).__name__}: {err}"
    return text if len(text) <= limit else text[: limit - 3] + "..."


class IngestionError(Exception):
    """Some files of an export failed; every other file was imported."""

    def __init__(self, failures: dict):
        self.failures = failures
        listed = "; ".join(f"{name}: {brief(err)}" for name, err in failures.items())
        super().__init__(
            f"Could not import {listed}. The other files were imported."
        )


class HeldBack(Exception):
    """A file not imported because a file it is merged with failed."""


# The files stored merged, one row per day, and the columns each one fills.
# A file that gives no rows this import (missing, header only, not merged)
# leaves its columns as stored: the upsert would set them to NULL. The id
# is not kept: a day's row takes the id of the rows given, as before, and
# two rows of one file for the same day stay the last one whole.
MERGED = {
    models.Sleep: {
        "dailysleep.csv": ("score", "contributors"),
        "sleeptime.csv": ("optimal_bedtime", "recommendation", "status"),
        "dailyspo2.csv": ("average_spo2", "breathing_disturbance_index"),
    },
    models.Readiness: {
        "dailyreadiness.csv": (
            "score", "temperature_deviation",
            "temperature_trend_deviation", "contributors",
        ),
        "dailystress.csv": ("stress_high", "recovery_high", "day_summary"),
    },
}


def kept_columns(model, used) -> list:
    """The columns of model's merged files that are not in used."""
    return [
        col
        for name, cols in MERGED[model].items()
        if name not in used
        for col in cols
    ]


class OuraParser(IngestionBase):
    def __init__(self, session: Session):
        super().__init__(session)
        self.sleep_processor = SleepProcessor(session)
        self.activity_processor = ActivityProcessor(session)
        self.readiness_processor = ReadinessProcessor(session)
        self.common_processor = CommonProcessor(session)
        # File name -> rows left out of it, for the last parse_directory.
        self.skipped: dict = {}

    def _skipped_total(self) -> int:
        return sum(
            p.skipped_rows
            for p in (
                self.sleep_processor,
                self.activity_processor,
                self.readiness_processor,
                self.common_processor,
            )
        )

    def parse_zip(self, zip_path: str):
        """Extracts ZIP and parses all contained CSVs, handling nested folders."""
        with tempfile.TemporaryDirectory() as temp_dir:
            try:
                with zipfile.ZipFile(zip_path, "r") as zip_ref:
                    zip_ref.extractall(temp_dir)
            except zipfile.BadZipFile:
                logger.error(f"Error: Invalid ZIP file at {zip_path}")
                return

            # Recursively search for a directory containing data files
            target_dir = temp_dir
            found_csvs = []
            for root, dirs, files in os.walk(temp_dir):
                if "dailysleep.csv" in files or "dailyactivity.csv" in files:
                    target_dir = root
                    found_csvs = files
                    break

            if not found_csvs:
                logger.warning("No Oura CSV files found in the ZIP archive!")
            else:
                logger.info(f"Found data in: {target_dir}")

            self.parse_directory(target_dir)

    def parse_directory(self, dir_path: str):
        """Parses all supported CSV files in the directory, merging related
        files. A file that fails is logged and skipped, the rest still go in,
        and IngestionError at the end names each one that failed. Rows a
        processor left out are counted per file in self.skipped."""
        failures: dict = {}
        self.skipped = {}

        def read(filename):
            before = self.skipped_rows
            try:
                df = self._read_csv_robust(os.path.join(dir_path, filename))
            except Exception as e:
                logger.error(f"Could not read {filename}: {brief(e)}")
                failures[filename] = e
                return None
            # Lines the reader could not place.
            if self.skipped_rows > before:
                left_out = self.skipped_rows - before
                logger.warning(f"{filename}: left out {left_out} rows")
                self.skipped[filename] = self.skipped.get(filename, 0) + left_out
            return df

        def run(filename, func, *args):
            before = self._skipped_total()
            try:
                func(*args)
                left_out = self._skipped_total() - before
                if left_out:
                    logger.warning(f"{filename}: left out {left_out} rows")
                    self.skipped[filename] = self.skipped.get(filename, 0) + left_out
            except Exception as e:
                # Drop whatever the processor left pending, or the next
                # file's query would flush it in.
                self.session.rollback()
                logger.error(f"Could not import {filename}: {brief(e)}")
                failures[filename] = e

        def held(*group):
            """True when a file of group failed to read. The group is stored
            merged, one row per day, so a part alone would set the missing
            file's columns to NULL on every stored day: hold the rest back
            and name each one that exists."""
            bad = [name for name in group if name in failures]
            if not bad:
                return False
            for name in group:
                if name not in failures and os.path.exists(os.path.join(dir_path, name)):
                    failures[name] = HeldBack(
                        f"not imported: it is stored merged with {', '.join(bad)}"
                    )
            return True

        self._parse_files(dir_path, read, run, held)
        if failures:
            raise IngestionError(failures)

    def _parse_files(self, dir_path, read, run, held):

        # --- 1. Sleep Data ---
        # Merge dailysleep.csv + sleeptime.csv + dailyspo2.csv
        sleep_df = read("dailysleep.csv")
        sleeptime_df = read("sleeptime.csv")
        spo2_df = read("dailyspo2.csv")

        if held("dailysleep.csv", "sleeptime.csv", "dailyspo2.csv"):
            sleep_df = sleeptime_df = spo2_df = None

        merged_sleep = sleep_df
        used = set()
        if sleep_df is not None and not sleep_df.empty:
            used.add("dailysleep.csv")

        # Merge sleeptime
        if sleeptime_df is not None and not sleeptime_df.empty:
            if merged_sleep is not None and not merged_sleep.empty:
                if "day" in merged_sleep.columns and "day" in sleeptime_df.columns:
                    merged_sleep = pd.merge(
                        merged_sleep,
                        sleeptime_df,
                        on="day",
                        how="outer",
                        suffixes=("", "_time"),
                    )
                    used.add("sleeptime.csv")
            else:
                merged_sleep = sleeptime_df
                used.add("sleeptime.csv")

        # Merge spo2
        if spo2_df is not None and not spo2_df.empty:
            if merged_sleep is not None and not merged_sleep.empty:
                if "day" in merged_sleep.columns and "day" in spo2_df.columns:
                    merged_sleep = pd.merge(
                        merged_sleep,
                        spo2_df,
                        on="day",
                        how="outer",
                        suffixes=("", "_spo2"),
                    )
                    used.add("dailyspo2.csv")
            else:
                merged_sleep = spo2_df
                used.add("dailyspo2.csv")

        if merged_sleep is not None and not merged_sleep.empty:
            logger.info("Processing Sleep Data...")
            run(
                "dailysleep.csv",
                self.sleep_processor.process_sleep,
                merged_sleep,
                kept_columns(models.Sleep, used),
            )

        # --- 2. Readiness Data ---
        # Merge dailyreadiness.csv + dailystress.csv
        readiness_df = read("dailyreadiness.csv")
        stress_df = read("dailystress.csv")
        if held("dailyreadiness.csv", "dailystress.csv"):
            readiness_df = stress_df = None

        readiness = self.readiness_processor.process_readiness
        only_readiness = kept_columns(models.Readiness, {"dailyreadiness.csv"})
        if readiness_df is not None and not readiness_df.empty:
            if stress_df is not None and not stress_df.empty:
                if "day" in readiness_df.columns and "day" in stress_df.columns:
                    merged_readiness = pd.merge(
                        readiness_df,
                        stress_df,
                        on="day",
                        how="outer",
                        suffixes=("", "_stress"),
                    )
                    logger.info("Processing Readiness Data...")
                    run("dailyreadiness.csv", readiness, merged_readiness)
                else:
                    run("dailyreadiness.csv", readiness, readiness_df, only_readiness)
            else:
                logger.info("Processing Readiness Data...")
                run("dailyreadiness.csv", readiness, readiness_df, only_readiness)
        elif stress_df is not None and not stress_df.empty:
            logger.info("Processing dailystress.csv as Readiness...")
            run(
                "dailystress.csv",
                readiness,
                stress_df,
                kept_columns(models.Readiness, {"dailystress.csv"}),
            )

        # --- 3. Activity & Other Data ---

        # Activity
        act_df = read("dailyactivity.csv")
        if act_df is not None and not act_df.empty:
            logger.info("Processing Activity Data...")
            run("dailyactivity.csv", self.activity_processor.process_activity, act_df)

        # Resilience
        res_df = read("dailyresilience.csv")
        if res_df is not None and not res_df.empty:
            run("dailyresilience.csv", self.readiness_processor.process_resilience, res_df)

        # Stress (Daytime) - Merged into Activity by processor
        day_stress_df = read("daytimestress.csv")
        if day_stress_df is not None and not day_stress_df.empty:
            run("daytimestress.csv", self.activity_processor.process_stress, day_stress_df)

        # File-based processors
        path_map = {
            "sleepmodel.csv": self.sleep_processor.process_sleep_session,
            "workout.csv": self.activity_processor.process_workout,
            "session.csv": self.activity_processor.process_meditation,
            "heartrate.csv": self.common_processor.process_heart_rate,
            "temperature.csv": self.common_processor.process_temperature,
        }

        for filename, func in path_map.items():
            fpath = os.path.join(dir_path, filename)
            if os.path.exists(fpath):
                logger.info(f"Processing {filename}...")
                run(filename, func, fpath)

        # DataFrame-based common processors
        common_map = {
            "ringconfiguration.csv": self.common_processor.process_ring_configuration,
            "enhancedtag.csv": self.common_processor.process_tag,
            "dailycardiovascularage.csv": self.common_processor.process_cardiovascular_age,
            "ringbatterylevel.csv": self.common_processor.process_ring_battery,
        }

        for filename, process_df in common_map.items():
            fpath = os.path.join(dir_path, filename)
            if os.path.exists(fpath):
                df = read(filename)
                if df is not None and not df.empty:
                    run(filename, process_df, df)
