import json

from django.test import TestCase

from monitoring.management.commands.mqtt_subscriber import Command as MqttSubscriberCommand

from .models import SensorData, SystemSetting
from simulator import MQTTSimulator


class LoadTemperatureApiTests(TestCase):
    def test_config_page_sets_csrf_cookie_and_current_load_name(self):
        SystemSetting.objects.create(key="load_name", value="Pompa Air")

        response = self.client.get("/config/")

        self.assertEqual(response.status_code, 200)
        self.assertIn("csrftoken", self.client.cookies)
        self.assertContains(response, 'value="Pompa Air"')

    def test_latest_data_includes_temperature_and_saved_load_name(self):
        SystemSetting.objects.create(key="load_name", value="Pompa Air")
        SensorData.objects.create(
            device_id="ESP32-001",
            system="PLTS",
            voltage=24,
            current=1,
            power=24,
            suhu_beban=31.5,
        )

        response = self.client.get("/api/latest/")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["load_name"], "Pompa Air")
        self.assertEqual(payload["PLTS"]["suhu_beban"], 31.5)

    def test_set_load_name_saves_trimmed_name(self):
        response = self.client.post(
            "/api/set-load-name/",
            data=json.dumps({"load_name": "  Pompa Air  "}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["load_name"], "Pompa Air")
        self.assertEqual(
            SystemSetting.objects.get(key="load_name").value,
            "Pompa Air",
        )

    def test_set_load_name_rejects_blank_name(self):
        response = self.client.post(
            "/api/set-load-name/",
            data=json.dumps({"load_name": "   "}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 400)


class FakeMqttMessage:
    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = json.dumps(payload).encode("utf-8")


class SimulatorPayloadTests(TestCase):
    def setUp(self):
        self.simulator = MQTTSimulator(
            broker="localhost",
            port=1883,
            device_id="ESP32-001",
            prefix="Bangkit/ESP32-001/sensor",
            interval=2.0,
        )

    def test_plts_payload_has_all_fields_from_firmware(self):
        plts, pltb, battery = self.simulator._build_payloads("normal")

        self.assertTrue({
            "device_id", "system", "voltage", "current", "power",
            "pv_voltage", "pv_current", "pv_power",
            "batt_voltage", "batt_current", "batt_soc", "batt_temp",
            "dev_temp", "suhu_beban", "energy_today", "energy_total",
            "relay", "threshold",
        }.issubset(plts.keys()))
        self.assertTrue({"device_id", "system", "voltage", "current", "power", "relay", "threshold"}.issubset(pltb.keys()))
        self.assertTrue({"device_id", "system", "voltage", "current", "power", "soc", "temp", "relay"}.issubset(battery.keys()))

        self.assertGreater(plts["suhu_beban"], 0)
        self.assertGreater(plts["batt_temp"], 0)
        self.assertGreater(plts["dev_temp"], 0)

    def test_subscriber_stores_simulator_temperature_and_data(self):
        plts, pltb, battery = self.simulator._build_payloads("normal")
        command = MqttSubscriberCommand()

        command.on_message(
            None, None,
            FakeMqttMessage("Bangkit/ESP32-001/sensor/PLTS", plts),
        )
        command.on_message(
            None, None,
            FakeMqttMessage("Bangkit/ESP32-001/sensor/PLTB", pltb),
        )
        command.on_message(
            None, None,
            FakeMqttMessage("Bangkit/ESP32-001/sensor/BATTERY", battery),
        )

        self.assertEqual(SensorData.objects.count(), 3)
        saved_plts = SensorData.objects.get(system="PLTS")
        saved_battery = SensorData.objects.get(system="BATTERY")
        self.assertAlmostEqual(saved_plts.suhu_beban, plts["suhu_beban"])
        self.assertAlmostEqual(saved_plts.voltage, plts["voltage"])
        self.assertAlmostEqual(saved_battery.soc, battery["soc"])

        response = self.client.get("/api/latest/")
        payload = response.json()
        self.assertEqual(payload["status"], "online")
        self.assertAlmostEqual(payload["suhu_beban"], plts["suhu_beban"])
        self.assertAlmostEqual(payload["battery"]["voltage"], battery["voltage"])

