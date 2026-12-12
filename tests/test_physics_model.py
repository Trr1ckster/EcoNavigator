import unittest

import numpy as np

from vehicle.physics_model import calculate_trip_profile, fuel_l100km
from vehicle.vehicle_model import VehicleModel


class PhysicsModelTests(unittest.TestCase):
    def setUp(self):
        self.vehicle = VehicleModel()

    def test_consumption_is_positive_for_normal_driving(self):
        values = fuel_l100km(np.array([50.0, 80.0, 100.0]), self.vehicle)
        self.assertTrue(np.all(np.isfinite(values)))
        self.assertTrue(np.all(values > 0))

    def test_profile_returns_integrated_trip_summary(self):
        coords = [
            (52.5200, 13.4050),
            (52.5250, 13.4100),
            (52.5300, 13.4150),
            (52.5350, 13.4200),
        ]
        segment_distances = [650.0, 650.0, 650.0]
        profile, summary = calculate_trip_profile(
            coords, self.vehicle, segment_distances_m=segment_distances
        )

        self.assertEqual(len(profile), len(coords))
        self.assertGreater(summary["distance_km"], 0)
        self.assertGreater(summary["fuel_l"], 0)
        self.assertGreater(summary["time_h"], 0)
        self.assertTrue(np.isfinite(profile["speed"]).all())
        self.assertTrue(np.isfinite(profile["fuel_total"]).all())
        self.assertNotIn("slope_pct", profile.columns)
        self.assertNotIn("altitude", profile.columns)

    def test_flat_road_fuel_matches_reference(self):
        speeds = np.array([30.0, 50.0, 80.0, 100.0, 120.0, 130.0])
        expected = np.array([3.68840493, 4.24457222, 5.20457845, 5.88867392, 6.48766512, 7.06078656])
        lossless = VehicleModel(drivetrain_efficiency=1.0)
        np.testing.assert_allclose(fuel_l100km(speeds, lossless), expected, rtol=1e-8, atol=1e-8)

    def test_engine_power_changes_fuel_only(self):
        coords = [(55.00, 37.00), (55.02, 37.02), (55.04, 37.04)]
        args = dict(segment_distances_m=[1000, 1000], segment_speeds_kmh=[60, 130])
        normal, baseline = calculate_trip_profile(coords, self.vehicle, **args)
        weak, changed = calculate_trip_profile(coords, VehicleModel(max_engine_power_kw=15), **args)
        self.assertEqual(list(normal.speed), [60, 60, 130])
        np.testing.assert_array_equal(weak.speed, normal.speed)
        self.assertEqual(changed["time_h"], baseline["time_h"])
        self.assertNotEqual(changed["fuel_l"], baseline["fuel_l"])

    def test_transmission_loss_increases_fuel_at_cruise_speed(self):
        lossless = VehicleModel(drivetrain_efficiency=1.0)
        self.assertGreater(fuel_l100km(90, self.vehicle), fuel_l100km(90, lossless))

    def test_mass_increase_does_not_reduce_consumption(self):
        speed = np.array([80.0, 100.0])
        heavier = VehicleModel(vehicle_mass_kg=1800.0, cargo_mass_kg=200.0)
        self.assertTrue(np.all(fuel_l100km(speed, heavier) > fuel_l100km(speed, self.vehicle)))

    def test_invalid_profile_is_rejected(self):
        with self.assertRaises(ValueError):
            calculate_trip_profile([(52.5, 13.4)], self.vehicle)

    def test_invalid_segment_distances_are_rejected(self):
        with self.assertRaises(ValueError):
            calculate_trip_profile(
                [(52.5, 13.4), (52.6, 13.5)],
                self.vehicle,
                segment_distances_m=[0.0],
            )


if __name__ == "__main__":
    unittest.main()
