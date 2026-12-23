"""Time zones must resolve on a machine with no system time zone database, as on Windows."""

import unittest
import zoneinfo


class TimeZonesWithoutASystemDatabase(unittest.TestCase):
    def setUp(self) -> None:
        zoneinfo.reset_tzpath(to=[])
        zoneinfo.ZoneInfo.clear_cache()

    def tearDown(self) -> None:
        zoneinfo.reset_tzpath()
        zoneinfo.ZoneInfo.clear_cache()

    def test_zones_come_from_the_tzdata_package(self) -> None:
        for name in ("UTC", "Africa/Cairo", "Africa/Khartoum", "Asia/Riyadh"):
            self.assertEqual(zoneinfo.ZoneInfo(name).key, name)
        self.assertIn("Africa/Khartoum", zoneinfo.available_timezones())


if __name__ == "__main__":
    unittest.main()
