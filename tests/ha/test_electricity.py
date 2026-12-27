import importlib.util
from pathlib import Path
import sys
import types
import unittest


def _load_electricity_module():
    root = Path(__file__).resolve().parents[2] / "custom_components" / "local_first_ai_gateway"
    # Lightweight stubs so this test runs without installing full Home Assistant.
    ha = types.ModuleType("homeassistant")
    ha_core = types.ModuleType("homeassistant.core")
    ha_core.callback = lambda fn: fn
    ha_helpers = types.ModuleType("homeassistant.helpers")
    ha_event = types.ModuleType("homeassistant.helpers.event")
    ha_event.async_track_state_change_event = lambda hass, entities, cb: (lambda: None)
    sys.modules.setdefault("homeassistant", ha)
    sys.modules.setdefault("homeassistant.core", ha_core)
    sys.modules.setdefault("homeassistant.helpers", ha_helpers)
    sys.modules.setdefault("homeassistant.helpers.event", ha_event)

    pkg = types.ModuleType("local_first_ai_gateway_testpkg")
    pkg.__path__ = [str(root)]
    sys.modules[pkg.__name__] = pkg

    const_spec = importlib.util.spec_from_file_location(f"{pkg.__name__}.const", root / "const.py")
    const_mod = importlib.util.module_from_spec(const_spec)
    sys.modules[const_spec.name] = const_mod
    const_spec.loader.exec_module(const_mod)

    elec_spec = importlib.util.spec_from_file_location(f"{pkg.__name__}.electricity", root / "electricity.py")
    elec_mod = importlib.util.module_from_spec(elec_spec)
    sys.modules[elec_spec.name] = elec_mod
    elec_spec.loader.exec_module(elec_mod)
    return const_mod, elec_mod


class _FakeState:
    def __init__(self, state, unit=None):
        self.state = str(state)
        self.attributes = {"unit_of_measurement": unit} if unit is not None else {}


class _FakeStates:
    def __init__(self, mapping):
        self._mapping = mapping

    def get(self, entity_id):
        return self._mapping.get(entity_id)


class _FakeHass:
    def __init__(self, mapping):
        self.states = _FakeStates(mapping)


class ElectricityTelemetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.const, cls.elec = _load_electricity_module()

    def test_unconfigured_defaults_off_without_hardcoded_entities(self):
        hass = _FakeHass({
            "input_number.electricity_price_per_kwh": _FakeState("0.35", "EUR/kWh"),
        })
        payload = self.elec.build_electricity_payload(hass, {})
        self.assertFalse(payload["configured"])
        self.assertIsNone(payload["pricePerKwh"])
        self.assertIsNone(payload["desktopEnergyKwh"])

    def test_configured_entities_normalize_units_and_currency(self):
        hass = _FakeHass({
            "input_number.my_kwh_price": _FakeState("0.32", "€/kWh"),
            "input_number.my_base_fee": _FakeState("15.50", "EUR"),
            "sensor.pc_power": _FakeState("0.25", "kW"),
            "sensor.pc_energy": _FakeState("12500", "Wh"),
            "sensor.home_daily": _FakeState("14.2", "kWh"),
        })
        options = {
            self.const.CONF_ELECTRICITY_PRICE_ENTITY: "input_number.my_kwh_price",
            self.const.CONF_ELECTRICITY_BASE_PRICE_ENTITY: "input_number.my_base_fee",
            self.const.CONF_ELECTRICITY_DESKTOP_POWER_ENTITY: "sensor.pc_power",
            self.const.CONF_ELECTRICITY_DESKTOP_ENERGY_ENTITY: "sensor.pc_energy",
            self.const.CONF_ELECTRICITY_HOUSE_DAILY_ENERGY_ENTITY: "sensor.home_daily",
        }
        payload = self.elec.build_electricity_payload(hass, options)
        self.assertTrue(payload["configured"])
        self.assertAlmostEqual(payload["pricePerKwh"], 0.32)
        self.assertAlmostEqual(payload["basePriceMonthly"], 15.50)
        self.assertAlmostEqual(payload["desktopPowerWatts"], 250.0)
        self.assertAlmostEqual(payload["desktopEnergyKwh"], 12.5)
        self.assertAlmostEqual(payload["houseDailyEnergyKwh"], 14.2)
        self.assertEqual(payload["currency"], "EUR")


if __name__ == "__main__":
    unittest.main()
