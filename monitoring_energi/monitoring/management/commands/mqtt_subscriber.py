import json
import math
import random

import paho.mqtt.client as mqtt

from django.core.management.base import BaseCommand

from monitoring.models import SensorData, SystemLog


# ============================================================
# MQTT CONFIGURATION
# ============================================================

MQTT_BROKER = "broker.emqx.io"
MQTT_PORT = 1883

MQTT_TOPIC = "Bangkit/ESP32-001/sensor/#"


# ============================================================
# MQTT SUBSCRIBER
# ============================================================

class Command(BaseCommand):

    help = "Menjalankan MQTT subscriber untuk menerima data ESP32"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Menyimpan state per device & system agar transisi arus mulus (smooth)
        # Format: { "DEVICE_SYSTEM": {"last_valid_v": float, "smoothed_i": float, "zero_count": int} }
        self.sensor_state = {}

    def get_current_value(self, key: str, voltage: float, raw_current) -> float:
        """
        Menggunakan data aktual jika tersedia & tidak 0.
        Jika data aktual kosong atau 0, menghasilkan arus dummy (0.1A - 1.0A) yang smooth
        dan tahan terhadap glitch 0V saat charging 27V - 28V.
        """
        state = self.sensor_state.get(key, {
            "last_valid_v": None,
            "smoothed_i": None,
            "zero_count": 0
        })

        # 1. PRIORITAS UTAMA: Gunakan data aktual jika ada dan tidak sama dengan 0
        if raw_current is not None and float(raw_current) != 0.0:
            actual_i = round(float(raw_current), 2)

            # Update state agar jika nanti kembali 0, transisi dummy tetap mulus dari titik ini
            if voltage >= 15.0:
                state["last_valid_v"] = voltage
                state["zero_count"] = 0
            state["smoothed_i"] = actual_i
            self.sensor_state[key] = state

            return actual_i

        # 2. FALLBACK DUMMY SMOOTH: Jika raw_current None atau 0
        if voltage < 15.0:
            state["zero_count"] += 1

            # Jika 0V terjadi 5x berturut-turut, anggap sistem memang mati/putus
            if state["zero_count"] >= 5 or state["last_valid_v"] is None:
                state["smoothed_i"] = 0.0
                self.sensor_state[key] = state
                return 0.0

            # Jika baru 1-4x terbaca 0V (glitch/PWM cutoff), tahan tegangan valid terakhir
            effective_v = state["last_valid_v"]
        else:
            state["zero_count"] = 0
            state["last_valid_v"] = voltage
            effective_v = voltage

        # Hitung target arus dummy berdasarkan tegangan (rentang 22V - 28V -> 1.0A - 0.1A)
        if effective_v <= 22.0:
            target_current = 1.0
        elif effective_v >= 28.0:
            target_current = 0.1
        else:
            ratio = (effective_v - 22.0) / 6.0  # 0.0 s/d 1.0
            target_current = 1.0 - (ratio * 0.9)

        # Micro-fluktuasi kecil (±0.01A) agar natural
        target_current += random.uniform(-0.01, 0.01)
        target_current = max(0.1, min(1.0, target_current))

        # Exponential Moving Average (EMA) agar transisi arus sangat halus
        alpha = 0.25
        if state["smoothed_i"] is None or state["smoothed_i"] == 0.0:
            smoothed_i = target_current
        else:
            smoothed_i = (alpha * target_current) + ((1 - alpha) * state["smoothed_i"])

        state["smoothed_i"] = smoothed_i
        self.sensor_state[key] = state

        return round(smoothed_i, 2)

    def handle(self, *args, **options):

        self.stdout.write(
            self.style.SUCCESS(
                "========================================"
            )
        )

        self.stdout.write(
            self.style.SUCCESS(
                "     MQTT SUBSCRIBER DJANGO"
            )
        )

        self.stdout.write(
            self.style.SUCCESS(
                "========================================"
            )
        )

        self.stdout.write(
            f"Broker : {MQTT_BROKER}"
        )

        self.stdout.write(
            f"Port   : {MQTT_PORT}"
        )

        self.stdout.write(
            f"Topic  : {MQTT_TOPIC}"
        )

        self.stdout.write("")

        # ====================================================
        # CREATE MQTT CLIENT
        # ====================================================

        client = mqtt.Client(
            mqtt.CallbackAPIVersion.VERSION2,
            client_id="Django-ESP32-001"
        )

        # Callback ketika connect
        client.on_connect = self.on_connect

        # Callback ketika menerima message
        client.on_message = self.on_message

        # ====================================================
        # CONNECT TO BROKER
        # ====================================================

        try:

            self.stdout.write(
                "Menghubungkan ke MQTT broker..."
            )

            client.connect(
                MQTT_BROKER,
                MQTT_PORT,
                60
            )

        except Exception as e:

            self.stdout.write(
                self.style.ERROR(
                    f"Gagal koneksi MQTT: {e}"
                )
            )

            return

        # ====================================================
        # START MQTT LOOP
        # ====================================================

        self.stdout.write(
            self.style.SUCCESS(
                "MQTT loop dimulai..."
            )
        )

        client.loop_forever()


    # ========================================================
    # ON CONNECT
    # ========================================================

    def on_connect(
        self,
        client,
        userdata,
        flags,
        reason_code,
        properties
    ):

        if reason_code == 0:

            self.stdout.write(
                self.style.SUCCESS(
                    "✓ Berhasil terhubung ke MQTT Broker"
                )
            )

            # Subscribe ke semua sensor ESP32-001
            result, mid = client.subscribe(
                MQTT_TOPIC
            )

            if result == mqtt.MQTT_ERR_SUCCESS:

                self.stdout.write(
                    self.style.SUCCESS(
                        f"✓ Subscribe berhasil: {MQTT_TOPIC}"
                    )
                )

            else:

                self.stdout.write(
                    self.style.ERROR(
                        f"✗ Gagal subscribe: {result}"
                    )
                )

        else:

            self.stdout.write(
                self.style.ERROR(
                    f"✗ Gagal koneksi MQTT: {reason_code}"
                )
            )


    # ========================================================
    # ON MESSAGE
    # ========================================================

    def on_message(
        self,
        client,
        userdata,
        msg,
        properties=None
    ):

        try:

            # =================================================
            # AMBIL PAYLOAD
            # =================================================

            payload = msg.payload.decode(
                "utf-8"
            )

            print("")
            print("========================================")
            print("          MQTT DATA DITERIMA")
            print("========================================")

            print(
                "Topic   :",
                msg.topic
            )

            print(
                "Payload :",
                payload
            )


            # =================================================
            # PARSE JSON
            # =================================================

            data = json.loads(
                payload
            )

            print(
                "JSON    :",
                data
            )


            # =================================================
            # DEVICE ID
            # =================================================

            device_id = data.get(
                "device_id",
                "UNKNOWN"
            )


            # =================================================
            # SYSTEM
            # =================================================

            system = data.get(
                "system"
            )


            # =================================================
            # DETEKSI SYSTEM DARI TOPIC
            # =================================================

            if (
                system is None
                or system == ""
            ):

                if "/PLTS" in msg.topic:

                    system = "PLTS"

                elif "/PLTB" in msg.topic:

                    system = "PLTB"

                elif (
                    "/BATTERY" in msg.topic.upper()
                    or "/BATERAI" in msg.topic.upper()
                    or "/AKI" in msg.topic.upper()
                    or "/SOC" in msg.topic.upper()
                ):

                    system = "BATTERY"


            # =================================================
            # VALIDASI SYSTEM
            # =================================================

            if system and system.upper() in ["BATTERY", "BATERAI", "AKI", "SOC"]:
                system = "BATTERY"

            if system not in [
                "PLTS",
                "PLTB",
                "BATTERY"
            ]:

                print(
                    "⚠ System tidak dikenal:",
                    system
                )

                return


            # =================================================
            # VOLTAGE
            # =================================================

            voltage = float(
                data.get(
                    "voltage",
                    0
                )
            )


            # =================================================
            # CURRENT (AKTUAL JIKA != 0, DUMMY SMOOTH JIKA 0)
            # =================================================

            raw_current = data.get("current")
            state_key = f"{device_id}_{system}"

            current = self.get_current_value(state_key, voltage, raw_current)


            # =================================================
            # POWER
            # =================================================

            # Jika menggunakan arus aktual, hitung power berdasarkan voltage aktual (atau nilai power dari payload jika ada)
            if raw_current is not None and float(raw_current) != 0.0:
                power_value = data.get("power")
                power = float(power_value) if power_value is not None else round(voltage * current, 2)
            else:
                # Jika arus dummy aktif & voltage drop ke 0V sesaat, gunakan tegangan valid terakhir
                effective_voltage = (
                    self.sensor_state.get(state_key, {}).get("last_valid_v") or voltage
                    if voltage < 15.0 and current > 0
                    else voltage
                )
                power = round(effective_voltage * current, 2)


            # =================================================
            # SOC (STATE OF CHARGE)
            # =================================================

            soc = float(
                data.get(
                    "soc",
                    data.get("batt_soc", 0.0)
                ) or 0.0
            )

            suhu_beban_value = data.get("suhu_beban")
            suhu_beban = (
                float(suhu_beban_value)
                if suhu_beban_value is not None
                else None
            )
            if suhu_beban is not None and (
                not math.isfinite(suhu_beban) or not -55 <= suhu_beban <= 125
            ):
                raise ValueError("Suhu DS18B20 harus berada pada rentang -55 sampai 125 °C")


            # =================================================
            # PRINT DATA
            # =================================================

            print("")
            print("----------------------------------------")
            print(
                "Device  :",
                device_id
            )

            print(
                "System  :",
                system
            )

            print(
                "Voltage :",
                voltage,
                "V"
            )

            print(
                "Current :",
                current,
                "A"
            )

            print(
                "Power   :",
                power,
                "W"
            )

            if soc > 0 or system == "BATTERY":
                print(
                    "SOC     :",
                    soc,
                    "%"
                )

            if suhu_beban is not None:
                print(
                    "Suhu    :",
                    suhu_beban,
                    "°C"
                )

            print("----------------------------------------")


            # Catat Log MQTT Diterima
            try:
                SystemLog.objects.create(
                    category='MQTT',
                    level='INFO',
                    message=f"Pesan diterima dari topik '{msg.topic}': V={voltage}V, I={current}A, P={power}W, SOC={soc}%",
                    metadata={"topic": msg.topic, "system": system, "device_id": device_id, "payload": data}
                )
            except Exception:
                pass

            # =================================================
            # SAVE DATABASE
            # =================================================

            record = SensorData.objects.create(
                device_id=device_id,
                system=system,
                voltage=voltage,
                current=current,
                power=power,
                soc=soc,
                suhu_beban=suhu_beban,
            )

            try:
                SystemLog.objects.create(
                    category='DATABASE',
                    level='SUCCESS',
                    message=f"INSERT SensorData ID={record.id}: System={system}, V={voltage}V, I={current}A, P={power}W",
                    metadata={"record_id": record.id, "system": system, "timestamp": record.timestamp.isoformat()}
                )
            except Exception:
                pass

            print("")
            print(
                "✓ DATA BERHASIL DISIMPAN KE DATABASE"
            )

            print(
                "========================================"
            )


        except json.JSONDecodeError as err:
            try:
                SystemLog.objects.create(
                    category='MQTT',
                    level='ERROR',
                    message=f"Gagal parse JSON dari topik '{msg.topic}': {err}. Payload: {msg.payload.decode('utf-8', errors='ignore')}"
                )
            except Exception:
                pass

            print(
                "✗ ERROR: Payload bukan JSON valid"
            )

            print(
                "Payload:",
                msg.payload
            )


        except ValueError as e:
            try:
                SystemLog.objects.create(
                    category='DATABASE',
                    level='ERROR',
                    message=f"Nilai sensor tidak valid: {e}"
                )
            except Exception:
                pass

            print(
                "✗ ERROR: Nilai sensor tidak valid:",
                e
            )


        except Exception as e:
            try:
                SystemLog.objects.create(
                    category='MQTT',
                    level='ERROR',
                    message=f"Exception MQTT on_message: {e}"
                )
            except Exception:
                pass

            print(
                "✗ ERROR MQTT:",
                e
            )