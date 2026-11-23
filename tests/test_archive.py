"""Offline checks against a public ESO metadata snapshot and controlled errors."""

from pathlib import Path
import unittest
from unittest.mock import patch

import astropy.units as u
from astropy.coordinates import FK5, SkyCoord
from astropy.coordinates.name_resolve import NameResolveError
from astropy.table import Table
import pandas as pd
from requests.exceptions import Timeout

from musetto.archive import query, recap

FIXTURE = Path(__file__).parent / "fixtures" / "ngc4748.ecsv"
CENTRE = SkyCoord(193.0522 * u.deg, -13.4152 * u.deg, frame="icrs")


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.table = Table.read(FIXTURE, format="ascii.ecsv")

    def files(self):
        with patch("musetto.archive.Eso") as eso:
            eso.return_value.query_instrument.return_value = self.table
            return query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg)

    def test_reference_groups_and_nominal_times(self):
        files = self.files()
        groups = recap(files).set_index("mode")
        self.assertEqual(len(files), 25)
        self.assertEqual(len(groups), 2)
        for mode, objects, skies, obs, total, duration in [
            ("WFM-NOAO-N", 8, 2, 2, 4400, "1 h 13 min 20 s"),
            ("NFM-AO-N", 12, 3, 3, 6000, "1 h 40 min"),
        ]:
            row = groups.loc[mode]
            self.assertEqual((row.n_object, row.n_sky, row.n_obs), (objects, skies, obs))
            self.assertEqual(row.object_exposure_s, total)
            self.assertEqual(row.object_time, duration)
            self.assertEqual(row.issues, "")
        self.assertEqual(groups.loc["WFM-NOAO-N", "sky_exposures"], "2 × 300 s")
        self.assertEqual(groups.loc["NFM-AO-N", "sky_exposures"], "3 × 200 s")
        self.assertNotIn("sky_exposure_s", groups.columns)
        self.assertEqual(str(files["date_obs"].dt.tz), "UTC")
        self.assertIn("DP.ID", files.columns)
        self.assertEqual(files.attrs["radius_arcmin"], 5)

    def test_identical_duplicate_does_not_change_totals(self):
        files = self.files()
        duplicated = pd.concat([files, files.iloc[[0]]], ignore_index=True)
        pd.testing.assert_frame_equal(recap(files), recap(duplicated))

    def test_conflicting_duplicate_is_rejected(self):
        files = self.files()
        changed = files.iloc[[0]].copy()
        changed["exposure_s"] += 1
        with self.assertRaisesRegex(ValueError, "Conflicting metadata"):
            recap(pd.concat([files, changed], ignore_index=True))

    def test_missing_duration_does_not_become_a_partial_total(self):
        files = self.files()
        index = files.loc[files["mode"].eq("NFM-AO-N") & files["type"].eq("OBJECT")].index[0]
        files.loc[index, "exposure_s"] = float("nan")
        row = recap(files).set_index("mode").loc["NFM-AO-N"]
        self.assertTrue(pd.isna(row.object_exposure_s))
        self.assertEqual(row.object_time, "unknown")
        self.assertIn("1 × unknown", row.object_exposures)
        self.assertIn("incomplete OBJECT", row.issues)

    def test_varied_exposures_are_summed_individually(self):
        files = self.files()
        index = files.loc[files["mode"].eq("NFM-AO-N") & files["type"].eq("OBJECT")].index[0]
        files.loc[index, "exposure_s"] = 400
        row = recap(files).set_index("mode").loc["NFM-AO-N"]
        self.assertEqual(row.object_exposure_s, 5900)
        self.assertEqual(row.object_exposures, "1 × 400 s + 11 × 500 s")

    def test_duration_rounding_carries_into_the_next_hour(self):
        files = self.files().iloc[[0]].copy()
        files["exposure_s"] = 3599.9999999
        self.assertEqual(recap(files).iloc[0].object_time, "1 h")

    def test_one_ob_can_have_multiple_executions_across_years(self):
        files = self.files()
        files = files.loc[files["ob_id"].eq(4246996)].copy()
        repeated = files.copy()
        repeated["dataset_id"] = repeated["dataset_id"].str.replace("2025-", "2026-", regex=False)
        repeated["date_obs"] += pd.Timedelta(days=365)
        repeated["obs_start"] = "2026-04-27T01:46:45"
        row = recap(pd.concat([files, repeated], ignore_index=True)).iloc[0]
        self.assertEqual((row.n_obs, row.n_executions, row.n_object), (1, 2, 8))
        self.assertEqual(row.date_start.year, 2025)
        self.assertEqual(row.date_end.year, 2026)

    def test_missing_ob_or_configuration_remains_unknown(self):
        files = self.files().iloc[[0]].copy()
        files["ob_id"] = pd.NA
        files["mode"] = pd.NA
        row = recap(files).iloc[0]
        self.assertTrue(pd.isna(row.n_obs))
        self.assertTrue(pd.isna(row.n_executions))
        self.assertTrue(pd.isna(row["mode"]))
        self.assertIn("missing grouping metadata", row.issues)

    def test_other_or_missing_types_are_visible(self):
        files = self.files().iloc[:2].copy()
        files["type"] = pd.array(["OTHER", pd.NA], dtype="string")
        row = recap(files).iloc[0]
        self.assertEqual((row.n_other, row.n_object), (2, 0))
        self.assertIn("inspect file details", row.issues)

    def test_invalid_durations_and_missing_ids_are_rejected(self):
        for bad in [-1, float("inf"), "not a duration"]:
            files = self.files().iloc[[0]].copy()
            files["exposure_s"] = bad
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                recap(files)
        files["exposure_s"] = 500
        files["dataset_id"] = pd.NA
        with self.assertRaisesRegex(ValueError, "dataset_id"):
            recap(files)

    def test_non_science_rows_cannot_inflate_the_summary(self):
        files = self.files().iloc[[0]].copy()
        files["category"] = "CALIB"
        with self.assertRaisesRegex(ValueError, "SCIENCE"):
            recap(files)

    def test_invalid_search_arguments_do_not_contact_services(self):
        cases = [{}, {"name": " "}, {"ra": 193}, {"ra": 360, "dec": 0},
                 {"ra": 0, "dec": 91}, {"ra": float("nan"), "dec": 0},
                 {"name": "NGC 4748", "ra": 193, "dec": -13},
                 {"name": "NGC 4748", "radius": 5},
                 {"name": "NGC 4748", "radius": -1 * u.arcmin},
                 {"name": "NGC 4748", "row_limit": 0}]
        with patch("musetto.archive.Eso") as eso, patch("musetto.archive.SkyCoord.from_name") as resolver:
            for arguments in cases:
                with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                    query(**arguments)
            eso.assert_not_called()
            resolver.assert_not_called()

    def test_name_and_coordinate_searches_agree(self):
        with patch("musetto.archive.Eso") as eso, patch(
            "musetto.archive.SkyCoord.from_name", return_value=CENTRE
        ):
            eso.return_value.query_instrument.return_value = self.table
            named = query("NGC 4748")
            coordinates = query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg)
            pd.testing.assert_frame_equal(named, coordinates)
            filters = eso.return_value.query_instrument.call_args.kwargs["column_filters"]
            self.assertEqual(filters["dp_cat"], "SCIENCE")
            self.assertEqual(filters["format"], "decimal")
            expected = CENTRE.transform_to(FK5(equinox="J2000"))
            self.assertAlmostEqual(float(filters["coord1"]), expected.ra.deg)

    def test_cone_filters_out_square_corners(self):
        table = self.table[:2].copy()
        for index, offset in enumerate([4, 6]):
            coordinate = CENTRE.directional_offset_by(45 * u.deg, offset * u.arcmin)
            fk5 = coordinate.transform_to(FK5(equinox="J2000"))
            table["RA"][index], table["DEC"][index] = fk5.ra.deg, fk5.dec.deg
        with patch("musetto.archive.Eso") as eso:
            eso.return_value.query_instrument.return_value = table
            files = query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg, radius=5 * u.arcmin)
            self.assertEqual(len(files), 1)
            self.assertAlmostEqual(files["separation_arcsec"].iloc[0], 240)

    def test_empty_search_has_a_usable_schema(self):
        with patch("musetto.archive.Eso") as eso:
            eso.return_value.query_instrument.return_value = None
            files = query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg)
            self.assertTrue(files.empty)
            self.assertTrue(recap(files).empty)
            self.assertIn("object_time", recap(files).columns)

    def test_row_limit_and_changed_schema_fail_explicitly(self):
        with patch("musetto.archive.Eso") as eso:
            eso.return_value.query_instrument.return_value = self.table
            with self.assertRaisesRegex(RuntimeError, "row_limit"):
                query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg, row_limit=25)
            table = self.table.copy()
            table.remove_column("INS MODE")
            eso.return_value.query_instrument.return_value = table
            with self.assertRaisesRegex(RuntimeError, "missing columns"):
                query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg)

    def test_network_failure_keeps_original_exception(self):
        with patch("musetto.archive.Eso") as eso:
            eso.return_value.query_instrument.side_effect = Timeout("test timeout")
            with self.assertRaisesRegex(RuntimeError, "ESO metadata query failed") as error:
                query(ra=CENTRE.ra.deg, dec=CENTRE.dec.deg)
            self.assertIsInstance(error.exception.__cause__, Timeout)

    def test_name_resolution_failure_is_not_an_empty_result(self):
        with patch("musetto.archive.SkyCoord.from_name", side_effect=NameResolveError("test failure")):
            with self.assertRaisesRegex(ValueError, "Could not resolve"):
                query("not a known object")


if __name__ == "__main__":
    unittest.main()
