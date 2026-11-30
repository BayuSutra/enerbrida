"""
SIMULATOR MQTT - ENERBRIDA MONITORING

Script ini mengirim data sensor palsu ke broker MQTT, persis seperti ESP32.
Gunakan script ini untuk menguji seluruh kondisi dashboard tanpa hardware.

Persiapan (buka 2 terminal terpisah):
  1. python manage.py mqtt_subscriber     <- menerima MQTT lalu simpan ke database
  2. python manage.py runserver           <- website

Lalu jalankan simulator di terminal ke-3:
  python simulator.py                     <- mode normal (online terus)
  python simulator.py sequence            <- demo semua kondisi (online, putus sesaat,
                                             offline >1 menit, pulih lagi)
  python simulator.py blip                <- putus-nyambung singkat (<1 menit)
  python simulator.py outage              <- online -> mati >1 menit -> pulih
  python simulator.py no-data             <- tidak mengirim data sama sekali
  python simulator.py standby             <- tegangan rendah (ATS standby)
  python simulator.py relay               <- bergantian PLTS / PLTB / standby

Lihat daftar lengkap: python simulator.py --help
"""

import argparse
import json
import random
import sys
import time

import paho.mqtt.client as mqtt


DEFAULT_BROKER = "broker.emqx.io"
DEFAULT_PORT = 1883
DEFAULT_DEVICE_ID = "ESP32-001"
DEFAULT_PREFIX = "Bangkit/ESP32-001/sensor"


def clock():
    return time.strftime("%H:%M:%S")


def log(message):
    print(f"[{clock()}] {message}", flush=True)


class MQTTSimulator:
    def __init__(self, broker, port, device_id, prefix, interval, threshold=24.0, show_payload=False):
        self.broker = broker
        self.port = port
        self.device_id = device_id
        self.prefix = prefix.rstrip("/")
        self.interval = interval
        self.threshold = threshold
        self.show_payload = show_payload
        self.client = None
        self.sent_count = 0
        self.closing = False
        self.energy_today = 0.0
        self.energy_total = 12850.0

    # ------------------------------------------------------------------
    # KONEKSI
    # ------------------------------------------------------------------
    def connect(self):
        print("=" * 64)
        print("            SIMULATOR MQTT - ENERBRIDA")
        print("=" * 64)
        print(f"Broker     : {self.broker}:{self.port}")
        print(f"Device ID  : {self.device_id}")
        print(f"Topic      : {self.prefix}/PLTS, /PLTB, /BATTERY")
        print(f"Interval   : {self.interval} detik")
        print(f"Threshold  : {self.threshold} V")
        print()
        print("Pastikan 'python manage.py mqtt_subscriber' sedang berjalan,")
        print("kalau tidak, data tidak akan masuk ke database/website.")
        print()

        client_id = f"SIM-{self.device_id}-{random.randint(1000, 9999)}"
        self.client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id=client_id,
        )
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect

        try:
            self.client.connect(self.broker, self.port, 60)
        except Exception as exc:
            print(f"[GAGAL] Tidak bisa konek ke broker MQTT: {exc}")
            sys.exit(1)

        self.client.loop_start()
        time.sleep(0.7)

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code == 0:
            log("Terhubung ke broker MQTT.")
        else:
            log(f"Gagal terhubung ke broker: {reason_code}")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        if self.closing:
            return
        log(f"Terputus dari broker MQTT (reason={reason_code}). Mencoba reconnect...")

    def close(self):
        if not self.client:
            return
        self.closing = True
        self.client.loop_stop()
        self.client.disconnect()
        log(f"Simulasi selesai. Total data terkirim: {self.sent_count} paket.")

    # ------------------------------------------------------------------
    # DATA SENSOR
    # ------------------------------------------------------------------
    def _build_payloads(self, profile="normal"):
        """
        profile:
          normal  -> semua sumber di atas threshold (PLTS & PLTB aktif)
          plts    -> hanya PLTS yang siap
          pltb    -> hanya PLTB yang siap
          standby -> semua tegangan rendah (< threshold 24V)

        Field payload disamakan dengan firmware ESP32 (publishSensorData),
        termasuk suhu, SOC, energi, relay, dan threshold.
        """
        if profile == "plts":
            plts_v = round(random.uniform(26.0, 28.5), 2)
            pltb_v = round(random.uniform(20.0, 22.5), 2)
        elif profile == "pltb":
            plts_v = round(random.uniform(20.0, 22.5), 2)
            pltb_v = round(random.uniform(25.5, 27.5), 2)
        elif profile == "standby":
            plts_v = round(random.uniform(19.0, 22.0), 2)
            pltb_v = round(random.uniform(18.0, 22.0), 2)
        else:
            plts_v = round(random.uniform(25.0, 28.0), 2)
            pltb_v = round(random.uniform(24.5, 27.0), 2)

        plts_i = round(random.uniform(1.5, 6.0), 2)
        pltb_i = round(random.uniform(0.5, 4.0), 2)

        soc = round(random.uniform(65.0, 95.0), 1)
        # Baterai 24V: 24.0V (~0%) sampai 28.8V (~100%)
        battery_v = round(24.0 + (soc / 100.0) * 4.8, 2)
        battery_i = round(random.uniform(1.0, 5.0), 2)

        # Suhu beban (DS18B20) & suhu baterai/perangkat
        load_temp = round(random.uniform(26.5, 29.5), 2)
        battery_temp = round(random.uniform(30.0, 34.0), 2)
        device_temp = round(random.uniform(38.0, 45.0), 2)

        plts_power = round(plts_v * plts_i, 2)
        pltb_power = round(pltb_v * pltb_i, 2)
        battery_power = round(battery_v * battery_i, 2)

        # Relay state seperti logika AUTO di firmware
        plts_ready = plts_v >= self.threshold
        pltb_ready = pltb_v >= self.threshold
        if plts_ready and pltb_ready:
            relay_state = 0 if plts_v >= pltb_v else 1
        elif plts_ready:
            relay_state = 0
        elif pltb_ready:
            relay_state = 1
        else:
            relay_state = -1

        # Energi PLTS terakumulasi (kWh)
        self.energy_today = round(self.energy_today + (plts_power * self.interval / 3600.0) / 1000.0, 3)
        self.energy_total = round(self.energy_total + (plts_power * self.interval / 3600.0) / 1000.0, 3)

        plts = {
            "device_id": self.device_id,
            "system": "PLTS",
            "voltage": plts_v,
            "current": plts_i,
            "power": plts_power,
            "pv_voltage": plts_v,
            "pv_current": plts_i,
            "pv_power": plts_power,
            "batt_voltage": battery_v,
            "batt_current": battery_i,
            "batt_soc": soc,
            "batt_temp": battery_temp,
            "dev_temp": device_temp,
            "suhu_beban": load_temp,
            "energy_today": self.energy_today,
            "energy_total": self.energy_total,
            "relay": relay_state,
            "threshold": self.threshold,
        }
        pltb = {
            "device_id": self.device_id,
            "system": "PLTB",
            "voltage": pltb_v,
            "current": pltb_i,
            "power": pltb_power,
            "relay": relay_state,
            "threshold": self.threshold,
        }
        battery = {
            "device_id": self.device_id,
            "system": "BATTERY",
            "voltage": battery_v,
            "current": battery_i,
            "power": battery_power,
            "soc": soc,
            "temp": battery_temp,
            "relay": relay_state,
        }
        return plts, pltb, battery

    def send_once(self, profile="normal", quiet=False):
        plts, pltb, battery = self._build_payloads(profile)

        ok = True
        for system, payload in (("PLTS", plts), ("PLTB", pltb), ("BATTERY", battery)):
            topic = f"{self.prefix}/{system}"
            if self.show_payload:
                log(f"PAYLOAD {system}: {json.dumps(payload, ensure_ascii=False)}")
            info = self.client.publish(topic, json.dumps(payload), qos=0)
            ok = ok and (info.rc == mqtt.MQTT_ERR_SUCCESS)

        self.sent_count += 1

        if not quiet:
            status = "OK" if ok else "GAGAL"
            log(
                f"[{status}] #{self.sent_count} | "
                f"PLTS {plts['voltage']:.2f}V {plts['power']:.2f}W | "
                f"PLTB {pltb['voltage']:.2f}V {pltb['power']:.2f}W | "
                f"Baterai {battery['voltage']:.2f}V SOC {battery['soc']:.1f}% | "
                f"Suhu beban {plts['suhu_beban']:.2f}C | Relay {plts['relay']}"
            )
        return ok

    # ------------------------------------------------------------------
    # TIMER
    # ------------------------------------------------------------------
    def send_for(self, seconds, profile="normal", quiet_every=0):
        """Kirim data terus-menerus selama `seconds` detik."""
        end = time.time() + seconds
        while time.time() < end:
            self.send_once(profile)
            remaining = end - time.time()
            if remaining <= 0:
                break
            time.sleep(min(self.interval, remaining))

    def silence(self, seconds, reason):
        """Berhenti mengirim data selama `seconds` detik."""
        log(f"=== JEDA: {reason} selama {seconds:.0f} detik ===")
        log("Data terakhir masih dipakai website sampai batas 1 menit.")
        end = time.time() + seconds
        next_report = 10
        while time.time() < end:
            remaining = end - time.time()
            time.sleep(min(1, remaining))
            if seconds >= 20 and (end - time.time()) <= (seconds - next_report):
                log(f"    ... masih jeda, sisa ±{max(0, int(end - time.time()))} detik")
                next_report += 10
        log("=== JEDA SELESAI ===")

    def wait_forever(self, reason):
        log(f"=== {reason} ===")
        log("Tekan CTRL+C untuk berhenti.")
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass

    # ------------------------------------------------------------------
    # SKENARIO
    # ------------------------------------------------------------------
    def scenario_normal(self, duration=None):
        log("SKENARIO NORMAL: mengirim data setiap interval (website harus ONLINE).")
        if duration:
            self.send_for(duration)
        else:
            self.wait_forever("Mengirim data terus-menerus")

    def scenario_blip(self):
        log("SKENARIO PUTUS-NYAMBUNG SESAAT (< 1 menit).")
        log("Website harus TETAP menampilkan data terakhir, tidak boleh berkedip/offline.")
        for cycle in range(3):
            log(f"--- Siklus {cycle + 1}/3: kirim 10 detik ---")
            self.send_for(10)
            self.silence(8, "gangguan singkat 8 detik")
            log("--- Kirim 10 detik ---")
            self.send_for(10)
            self.silence(25, "gangguan 25 detik (masih di bawah 1 menit)")

        log("--- Kirim 15 detik terakhir ---")
        self.send_for(15)
        log("SELESAI: seharusnya website tidak pernah masuk status Offline.")

    def scenario_outage(self):
        log("SKENARIO OUTAGE: online -> mati >1 menit -> pulih.")
        log("Fase 1: kirim data 15 detik (website ONLINE).")
        self.send_for(15)

        log("Fase 2: berhenti mengirim 75 detik.")
        log("  - 0-60 detik: data terakhir masih tampil.")
        log("  - >60 detik : website harus jadi ESP32 Offline, angka 0/--, animasi berhenti.")
        self.silence(75, "ESP32 seolah mati")

        log("Fase 3: kirim data lagi 20 detik (website harus pulih ke ONLINE).")
        self.send_for(20)

        log("Fase 4: berhenti lagi 70 detik (website Offline lagi).")
        self.silence(70, "ESP32 mati kedua kali")

        log("Fase 5: kirim data lagi 15 detik (website pulih).")
        self.send_for(15)
        log("SELESAI: semua perpindahan status sudah teruji.")

    def scenario_sequence(self):
        log("SKENARIO LENGKAP (sekitar 4-5 menit).")
        log("Amati website sambil skenario berjalan.")

        log("\n[1/5] ONLINE - kirim data 20 detik.")
        self.send_for(20)

        log("\n[2/5] PUTUS-NYAMBUNG SESAAAT - total 50 detik, semua jeda < 1 menit.")
        self.send_for(5)
        self.silence(10, "gangguan singkat")
        self.send_for(5)
        self.silence(20, "gangguan sedang")
        self.send_for(5)
        self.silence(10, "gangguan singkat")
        self.send_for(5)

        log("\n[3/5] OFFLINE - berhenti 75 detik. Setelah 60 detik website harus mati total.")
        self.silence(75, "ESP32 mati")

        log("\n[4/5] PULIH - kirim data 20 detik. Website harus kembali ONLINE.")
        self.send_for(20)

        log("\n[5/5] OFFLINE LAGI - berhenti 70 detik, lalu pulih 15 detik.")
        self.silence(70, "ESP32 mati lagi")
        self.send_for(15)

        log("\nSELESAI: online, putus sesaat, offline >1 menit, dan pemulihan sudah teruji.")

    def scenario_no_data(self, duration=120):
        log("SKENARIO NO DATA: terhubung ke broker tetapi TIDAK mengirim data.")
        log("Website harus menampilkan ESP32 Offline, semua angka 0/--, animasi mati.")
        log(f"Menunggu {duration} detik tanpa mengirim apa pun...")
        self.silence(duration, "tidak ada data sama sekali")

    def scenario_standby(self, duration=60):
        log("SKENARIO STANDBY: tegangan semua sumber di bawah threshold 24V.")
        log("Website harus menampilkan ATS Standby dan relay OFF.")
        self.send_for(duration, profile="standby")

    def scenario_relay(self):
        log("SKENARIO RELAY: bergantian sumber aktif setiap 20 detik.")
        phases = [
            ("PLTS tinggi, PLTB rendah", "plts"),
            ("PLTS rendah, PLTB tinggi", "pltb"),
            ("Keduanya rendah (standby)", "standby"),
            ("Keduanya tinggi (sumber tegangan tertinggi menang)", "normal"),
        ]
        for index, (label, profile) in enumerate(phases, start=1):
            log(f"[{index}/{len(phases)}] {label} - 20 detik")
            self.send_for(20, profile=profile)
        log("SELESAI: cek perubahan Relay 1 / Relay 2 dan aliran energi di website.")


def build_parser():
    parser = argparse.ArgumentParser(
        description="Simulator MQTT untuk menguji dashboard Enerbrida.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Contoh:\n"
            "  python simulator.py\n"
            "  python simulator.py sequence\n"
            "  python simulator.py blip\n"
            "  python simulator.py outage\n"
            "  python simulator.py no-data --duration 90\n"
            "  python simulator.py relay\n"
        ),
    )
    parser.add_argument(
        "scenario",
        nargs="?",
        default="normal",
        choices=["normal", "sequence", "blip", "outage", "no-data", "standby", "relay"],
        help="Skenario yang dijalankan (default: normal)",
    )
    parser.add_argument("--broker", default=DEFAULT_BROKER, help="Alamat broker MQTT")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port broker MQTT")
    parser.add_argument("--device", default=DEFAULT_DEVICE_ID, help="Device ID")
    parser.add_argument(
        "--prefix",
        default=DEFAULT_PREFIX,
        help="Prefix topik sensor (tanpa /PLTS, /PLTB, /BATTERY)",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=2.0,
        help="Jarak antar pengiriman data dalam detik (default: 2)",
    )
    parser.add_argument(
        "--threshold",
        type=float,
        default=24.0,
        help="Nilai threshold tegangan yang dikirim di payload (default: 24.0)",
    )
    parser.add_argument(
        "--show-payload",
        action="store_true",
        help="Tampilkan JSON lengkap yang dikirim (untuk memastikan semua field terkirim)",
    )
    parser.add_argument(
        "--duration",
        type=float,
        default=None,
        help="Batas waktu untuk skenario normal / no-data / standby (detik)",
    )
    return parser


def main():
    args = build_parser().parse_args()

    simulator = MQTTSimulator(
        broker=args.broker,
        port=args.port,
        device_id=args.device,
        prefix=args.prefix,
        interval=max(0.2, args.interval),
        threshold=args.threshold,
        show_payload=args.show_payload,
    )

    try:
        simulator.connect()

        if args.scenario == "normal":
            simulator.scenario_normal(duration=args.duration)
        elif args.scenario == "blip":
            simulator.scenario_blip()
        elif args.scenario == "outage":
            simulator.scenario_outage()
        elif args.scenario == "sequence":
            simulator.scenario_sequence()
        elif args.scenario == "no-data":
            simulator.scenario_no_data(duration=args.duration or 120)
        elif args.scenario == "standby":
            simulator.scenario_standby(duration=args.duration or 60)
        elif args.scenario == "relay":
            simulator.scenario_relay()
    except KeyboardInterrupt:
        print()
        log("Dihentikan oleh pengguna (CTRL+C).")
    finally:
        simulator.close()


if __name__ == "__main__":
    main()
