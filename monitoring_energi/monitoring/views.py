import csv
import datetime
import gzip
import io
import zoneinfo
from django.http import HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.csrf import ensure_csrf_cookie

from .models import SensorData, SystemSetting, SystemLog
import json
import paho.mqtt.publish as mqtt_publish

MQTT_BROKER = "broker.emqx.io"
MQTT_PORT = 1883
TOPIC_CONTROL_THRESHOLD = "Bangkit/ESP32-001/control/threshold"
TOPIC_CONTROL_RELAY = "Bangkit/ESP32-001/control/relay"


def log_event(category, level, message, metadata=None):
    try:
        SystemLog.objects.create(
            category=category,
            level=level,
            message=message,
            metadata=metadata
        )
    except Exception:
        pass


def get_current_threshold():
    setting, _ = SystemSetting.objects.get_or_create(
        key="voltage_threshold",
        defaults={"value": "24.0", "description": "Ambang batas tegangan minimum (V) untuk relay switching"}
    )
    try:
        return float(setting.value)
    except ValueError:
        return 24.0


def get_current_relay_mode():
    setting, _ = SystemSetting.objects.get_or_create(
        key="relay_control_mode",
        defaults={"value": "AUTO", "description": "Mode kontrol relay: AUTO, RELAY1_PLTS, RELAY2_PLTB, STANDBY"}
    )
    return setting.value.strip() or "AUTO"


def get_load_name():
    setting, _ = SystemSetting.objects.get_or_create(
        key="load_name",
        defaults={"value": "Beban", "description": "Nama beban yang ditampilkan pada dashboard"}
    )
    return setting.value.strip() or "Beban"


def get_device_timeout_seconds():
    """
    Batas waktu (detik) sebelum ESP32 dianggap tidak mengirim data baru.
    ESP32 mengirim data tiap ~2 detik. Nilai 60 detik dipakai agar jeda
    singkat tidak membuat tampilan berkedip, tetapi setelah 1 menit tanpa
    data baru dashboard akan dimatikan (offline).
    Nilai dapat diubah lewat SystemSetting tanpa perlu deploy ulang.
    """
    setting, _ = SystemSetting.objects.get_or_create(
        key="device_timeout_seconds",
        defaults={
            "value": "60",
            "description": "Batas waktu (detik) sebelum perangkat dianggap terputus (stale)"
        }
    )
    try:
        value = float(setting.value)
        return value if value > 0 else 60.0
    except (TypeError, ValueError):
        return 60.0


def set_relay_mode(request):
    """
    Endpoint POST untuk mengontrol relay secara langsung dari Web /config:
    - mode: 'AUTO' -> ESP32 otomatis memilih PLTS/PLTB berdasarkan voltage threshold
    - mode: 'RELAY1_PLTS' -> Paksa Relay 1 (PLTS) ON, Relay 2 OFF
    - mode: 'RELAY2_PLTB' -> Paksa Relay 2 (PLTB) ON, Relay 1 OFF
    - mode: 'STANDBY'     -> Kedua Relay OFF
    """
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Gunakan metode POST"}, status=405)

    try:
        body = json.loads(request.body.decode("utf-8")) if request.body else request.POST
        mode = str(body.get("mode", "")).strip().upper()

        VALID_MODES = ["AUTO", "RELAY1_PLTS", "RELAY2_PLTB", "STANDBY"]
        if mode not in VALID_MODES:
            return JsonResponse({
                "status": "error",
                "message": f"Mode tidak valid. Pilihan: {', '.join(VALID_MODES)}"
            }, status=400)

        setting, _ = SystemSetting.objects.get_or_create(key="relay_control_mode")
        old_mode = setting.value
        setting.value = mode
        setting.save()

        log_event("WEB", "SUCCESS", f"Mode Relay diubah dari '{old_mode}' menjadi '{mode}'")

        # Map mode ke state angka untuk ESP32
        # -2 = AUTO, 0 = PLTS (Relay 1), 1 = PLTB (Relay 2), -1 = STANDBY
        mode_map = {
            "AUTO": -2,
            "RELAY1_PLTS": 0,
            "RELAY2_PLTB": 1,
            "STANDBY": -1
        }
        state_int = mode_map[mode]

        # Publish ke MQTT agar ESP32 merespons seketika (< 100ms)
        payload = json.dumps({
            "mode": mode,
            "relay": state_int,
            "timestamp": timezone.now().strftime("%Y-%m-%d %H:%M:%S")
        })

        try:
            mqtt_publish.single(
                TOPIC_CONTROL_RELAY,
                payload=payload,
                hostname=MQTT_BROKER,
                port=MQTT_PORT,
                client_id="Django-Relay-Publisher"
            )
            log_event("MQTT", "SUCCESS", f"Publish kontrol relay '{mode}' (state {state_int}) ke topik '{TOPIC_CONTROL_RELAY}' berhasil")
        except Exception as mqtt_err:
            log_event("MQTT", "ERROR", f"Gagal publish kontrol relay ke MQTT broker: {mqtt_err}")

        return JsonResponse({"status": "success", "mode": mode, "relay_state": state_int})
    except Exception as e:
        log_event("WEB", "ERROR", f"Exception pada set_relay_mode: {e}")
        return JsonResponse({"status": "error", "message": str(e)}, status=500)


def set_threshold(request):
    """
    Endpoint POST untuk menyimpan threshold baru dari website
    dan meneruskannya via MQTT ke ESP32.
    """
    if request.method == "POST":
        try:
            body = json.loads(request.body.decode("utf-8")) if request.body else request.POST
            new_val = float(body.get("threshold", 24.0))
            if new_val < 0:
                log_event("WEB", "WARNING", f"Percobaan set threshold gagal: nilai {new_val} < 0")
                return JsonResponse({"status": "error", "message": "Threshold harus >= 0"}, status=400)

            setting, _ = SystemSetting.objects.get_or_create(key="voltage_threshold")
            old_val = setting.value
            setting.value = str(round(new_val, 2))
            setting.save()

            # Saat user mengubah threshold tegangan, otomatis kembalikan mode ke AUTO
            mode_setting, _ = SystemSetting.objects.get_or_create(key="relay_control_mode")
            mode_setting.value = "AUTO"
            mode_setting.save()

            log_event("WEB", "SUCCESS", f"Threshold tegangan berhasil diubah dari {old_val}V menjadi {setting.value}V (Mode Relay otomatis kembali ke AUTO)", {"old": old_val, "new": setting.value})

            # Publish threshold baru ke MQTT agar langsung ditangkap ESP32
            payload = json.dumps({"threshold": round(new_val, 2)})
            try:
                mqtt_publish.single(
                    TOPIC_CONTROL_THRESHOLD,
                    payload=payload,
                    hostname=MQTT_BROKER,
                    port=MQTT_PORT,
                    client_id="Django-Threshold-Publisher"
                )
                log_event("MQTT", "SUCCESS", f"Publish threshold {new_val}V ke broker '{MQTT_BROKER}' topik '{TOPIC_CONTROL_THRESHOLD}' berhasil")
            except Exception as mqtt_err:
                log_event("MQTT", "ERROR", f"Gagal publish threshold {new_val}V ke MQTT broker: {mqtt_err}")
                print(f"[WARN] Gagal publish threshold ke MQTT: {mqtt_err}")

            # Kirim juga sinyal AUTO ke kontrol relay ESP32 agar manual override lepas
            try:
                mqtt_publish.single(
                    TOPIC_CONTROL_RELAY,
                    payload=json.dumps({"mode": "AUTO", "relay": -2}),
                    hostname=MQTT_BROKER,
                    port=MQTT_PORT,
                    client_id="Django-Relay-Publisher"
                )
            except Exception:
                pass

            return JsonResponse({"status": "success", "threshold": round(new_val, 2)})
        except Exception as e:
            log_event("WEB", "ERROR", f"Exception pada set_threshold: {e}")
            return JsonResponse({"status": "error", "message": str(e)}, status=400)

    return JsonResponse({"status": "error", "message": "Gunakan metode POST"}, status=405)


def set_load_name(request):
    if request.method != "POST":
        return JsonResponse({"status": "error", "message": "Gunakan metode POST"}, status=405)

    try:
        body = json.loads(request.body.decode("utf-8")) if request.body else request.POST
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"status": "error", "message": "Format JSON tidak valid"}, status=400)

    if not isinstance(body, dict):
        return JsonResponse({"status": "error", "message": "Format data tidak valid"}, status=400)

    load_name = body.get("load_name")
    if not isinstance(load_name, str):
        return JsonResponse({"status": "error", "message": "Nama beban wajib diisi"}, status=400)

    load_name = load_name.strip()
    if not load_name or len(load_name) > 50:
        return JsonResponse(
            {"status": "error", "message": "Nama beban harus berisi 1 sampai 50 karakter"},
            status=400
        )

    setting, _ = SystemSetting.objects.get_or_create(key="load_name")
    setting.value = load_name
    setting.description = "Nama beban yang ditampilkan pada dashboard"
    setting.save()
    log_event("WEB", "SUCCESS", f"Nama beban dashboard diubah menjadi '{load_name}'")
    return JsonResponse({"status": "success", "load_name": load_name})


def api_logs(request):
    """
    Endpoint API realtime untuk mengambil log berdasarkan kategori:
    ALL, MQTT, WEB, DATABASE, DOWNLOAD, SYSTEM
    """
    category = request.GET.get("category", "ALL").upper()
    limit = int(request.GET.get("limit", 100))

    qs = SystemLog.objects.all()
    if category != "ALL":
        qs = qs.filter(category=category)

    logs = qs[:limit]
    data = []
    for log in logs:
        data.append({
            "id": log.id,
            "timestamp": log.created_at.strftime("%Y-%m-%d %H:%M:%S"),
            "category": log.category,
            "level": log.level,
            "message": log.message,
            "metadata": log.metadata,
        })

    # Tambahkan log akses viewer log secara periodik jika diinginkan
    return JsonResponse({
        "status": "success",
        "category": category,
        "count": len(data),
        "logs": data
    })


def api_clear_logs(request):
    """
    Menghapus log berdasarkan kategori atau seluruhnya
    """
    if request.method == "POST":
        category = request.POST.get("category") or (json.loads(request.body).get("category") if request.body else "ALL")
        category = category.upper()

        if category == "ALL":
            deleted_count, _ = SystemLog.objects.all().delete()
            log_event("SYSTEM", "INFO", "Seluruh System Log berhasil dibersihkan")
        else:
            deleted_count, _ = SystemLog.objects.filter(category=category).delete()
            log_event("SYSTEM", "INFO", f"System Log kategori '{category}' ({deleted_count} entri) dibersihkan")

        return JsonResponse({"status": "success", "deleted": deleted_count})
    return JsonResponse({"status": "error", "message": "POST required"}, status=405)


def trigger_ota(request):
    """
    Endpoint POST untuk mengupload file firmware (.bin) ESP32
    dan mengirim perintah OTA Update ke ESP32 via MQTT.
    """
    if request.method == "POST":
        firmware_file = request.FILES.get("firmware")
        if not firmware_file:
            log_event("SYSTEM", "WARNING", "Gagal upload OTA: Tidak ada file firmware yang dipilih")
            return JsonResponse({"status": "error", "message": "File firmware (.bin) wajib diunggah!"}, status=400)

        if not firmware_file.name.endswith(".bin"):
            log_event("SYSTEM", "WARNING", f"Gagal upload OTA: Ekstensi file {firmware_file.name} tidak valid")
            return JsonResponse({"status": "error", "message": "Format file harus berekstensi .bin!"}, status=400)

        import os
        import hashlib
        from django.conf import settings

        ota_dir = os.path.join(settings.MEDIA_ROOT, "firmware")
        os.makedirs(ota_dir, exist_ok=True)

        saved_path = os.path.join(ota_dir, "firmware_update.bin")
        md5_hash = hashlib.md5()
        with open(saved_path, "wb+") as destination:
            for chunk in firmware_file.chunks():
                destination.write(chunk)
                md5_hash.update(chunk)

        file_size_kb = round(os.path.getsize(saved_path) / 1024, 2)
        expected_md5 = md5_hash.hexdigest().lower()

        # Dapatkan IP LAN lokal yang sebenarnya agar ESP32 bisa mengakses (bukan 127.0.0.1 / localhost)
        import socket
        def get_local_ip():
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                # Menggunakan dummy connect untuk mencari default outgoing route IP
                s.connect(('8.8.8.8', 80))
                ip = s.getsockname()[0]
            except Exception:
                ip = '127.0.0.1'
            finally:
                s.close()
            return ip

        host = request.get_host()
        # Jika request dibuka dari localhost / 127.0.0.1, ubah menjadi IP LAN lokal
        if "127.0.0.1" in host or "localhost" in host:
            local_ip = get_local_ip()
            port = "8000"
            if ":" in host:
                port = host.split(":")[1]
            host = f"{local_ip}:{port}"

        firmware_url = f"http://{host}/media/firmware/firmware_update.bin"

        # Kirim perintah OTA ke ESP32 via MQTT lengkap dengan MD5 Checksum
        TOPIC_CONTROL_OTA = "Bangkit/ESP32-001/control/ota"
        ota_payload = json.dumps({
            "action": "UPDATE_OTA",
            "url": firmware_url,
            "filename": firmware_file.name,
            "size_kb": file_size_kb,
            "md5": expected_md5,
            "timestamp": timezone.now().strftime("%Y-%m-%d %H:%M:%S")
        })

        try:
            mqtt_publish.single(
                TOPIC_CONTROL_OTA,
                payload=ota_payload,
                hostname=MQTT_BROKER,
                port=MQTT_PORT,
                client_id="Django-OTA-Publisher"
            )
            log_event("SYSTEM", "SUCCESS", f"OTA Trigger terkirim ke ESP32. Firmware: {firmware_file.name} ({file_size_kb} KB), MD5: {expected_md5}, URL: {firmware_url}")
            log_event("MQTT", "INFO", f"Publish OTA command ke '{TOPIC_CONTROL_OTA}' berhasil dengan checksum MD5: {expected_md5}.")
            return JsonResponse({
                "status": "success",
                "message": f"Firmware berhasil diunggah ({file_size_kb} KB, MD5: {expected_md5[:8]}...). Sinyal update aman telah dikirimkan ke ESP32!",
                "url": firmware_url,
                "md5": expected_md5
            })
        except Exception as err:
            log_event("SYSTEM", "ERROR", f"Gagal mengirim trigger OTA via MQTT: {err}")
            return JsonResponse({
                "status": "error",
                "message": f"Firmware tersimpan tetapi gagal mengirim sinyal MQTT: {err}"
            }, status=500)

    return JsonResponse({"status": "error", "message": "Method POST required"}, status=405)


def dashboard(request):
    return render(
        request,
        "monitoring/dashboard.html"
    )


@ensure_csrf_cookie
def config_view(request):
    """
    Halaman backend tersembunyi (/config) khusus admin/engineer
    untuk mengatur ambang batas (threshold) relay tegangan serta kontrol langsung Relay 1 & Relay 2.
    """
    current_threshold = get_current_threshold()
    relay_mode = get_current_relay_mode()
    return render(
        request,
        "monitoring/config.html",
        {
            "current_threshold": current_threshold,
            "load_name": get_load_name(),
            "relay_mode": relay_mode
        }
    )


CSV_HEADERS = [
    "Waktu (Timestamp)",
    "Tegangan PLTS (V)",
    "Arus PLTS (A)",
    "Daya PLTS (W)",
    "Tegangan PLTB (V)",
    "Arus PLTB (A)",
    "Daya PLTB (W)",
    "Tegangan Baterai (V)",
    "Arus Baterai (A)",
    "Daya Baterai (W)",
    "SOC Baterai (%)",
    "Status Relay",
    "Indikator Pengisian Baterai",
]

BATTERY_ALIASES = {"BATTERY", "BATERAI", "AKI", "SOC"}
WIB = zoneinfo.ZoneInfo("Asia/Jakarta")


def _parse_hhmm(value, default):
    """Parse 'HH:MM' -> datetime.time. Kosong -> default. Salah format -> ValueError."""
    value = (value or "").strip()
    if not value:
        return default
    parts = value.split(":")
    return datetime.time(int(parts[0]), int(parts[1]))


def _charge_status(plts_v, pltb_v, min_v):
    plts_pass = plts_v >= min_v
    pltb_pass = pltb_v >= min_v
    if plts_pass and pltb_pass:
        return ("Dicas oleh PLTS", "PLTS (0)") if plts_v >= pltb_v else ("Dicas oleh PLTB", "PLTB (1)")
    if plts_pass:
        return "Dicas oleh PLTS", "PLTS (0)"
    if pltb_pass:
        return "Dicas oleh PLTB", "PLTB (1)"
    return "Tidak Charge", "Standby"


def _iter_export_rows(qs, min_v):
    """
    Generator baris CSV (list kolom), terbaru -> terlama.
    Record PLTS/PLTB/BATTERY yang selisihnya < 2 detik digabung jadi 1 baris.
    """
    rows = (
        qs.order_by("-timestamp")
        .values_list("timestamp", "system", "voltage", "current", "power", "soc")
        .iterator(chunk_size=2000)
    )

    def build(bucket_epoch, systems):
        plts = systems.get("PLTS")
        pltb = systems.get("PLTB")
        batt = systems.get("BATTERY")
        plts_v, plts_i, plts_p = (plts[0], plts[1], plts[2]) if plts else (0.0, 0.0, 0.0)
        pltb_v, pltb_i, pltb_p = (pltb[0], pltb[1], pltb[2]) if pltb else (0.0, 0.0, 0.0)
        batt_v, batt_i, batt_p = (batt[0], batt[1], batt[2]) if batt else (0.0, 0.0, 0.0)
        batt_soc = batt[3] if batt else None

        status_charge, status_relay = _charge_status(plts_v, pltb_v, min_v)
        time_str = datetime.datetime.fromtimestamp(bucket_epoch, tz=WIB).strftime("%Y-%m-%d %H:%M:%S")
        return [
            time_str,
            f"{plts_v:.2f}", f"{plts_i:.2f}", f"{plts_p:.2f}",
            f"{pltb_v:.2f}", f"{pltb_i:.2f}", f"{pltb_p:.2f}",
            f"{batt_v:.2f}", f"{batt_i:.2f}", f"{batt_p:.2f}",
            f"{batt_soc:.1f}" if batt_soc is not None else "",
            status_relay,
            status_charge,
        ]

    current_bucket = None
    systems = {}
    for ts, system, voltage, current, power, soc in rows:
        bucket = int(ts.timestamp() // 2) * 2
        if bucket != current_bucket:
            if current_bucket is not None:
                yield build(current_bucket, systems)
            current_bucket = bucket
            systems = {}
        name = (system or "").upper()
        if name in BATTERY_ALIASES:
            name = "BATTERY"
        systems.setdefault(name, (voltage, current, power, soc))

    if current_bucket is not None:
        yield build(current_bucket, systems)


class _Echo:
    """Pseudo-buffer untuk csv.writer pada StreamingHttpResponse."""
    def write(self, value):
        return value


def _export_csv_impl(request):
    """
    Export CSV. Query param (WIB):
      ?date=YYYY-MM-DD &start=HH:MM &end=HH:MM &compress=1|0

    compress=1 (default): dibuat penuh lalu dikirim gzip (Content-Encoding: gzip).
    compress=0          : di-stream baris demi baris tanpa kompresi (fallback).
    """
    now_local = timezone.localtime(timezone.now())
    date_param = request.GET.get("date", "").strip()
    start_param = request.GET.get("start", "").strip()
    end_param = request.GET.get("end", "").strip()
    compress = request.GET.get("compress", "1").strip() != "0"

    qs = SensorData.objects.all()
    start_label = end_label = None

    if date_param:
        try:
            parsed_date = datetime.date.fromisoformat(date_param)
            start_t = _parse_hhmm(start_param, datetime.time.min)
            end_t = _parse_hhmm(end_param, None)
        except (ValueError, IndexError):
            log_event("DOWNLOAD", "WARNING",
                      f"Export CSV ditolak: format tidak valid (date={date_param}, start={start_param}, end={end_param})")
            return JsonResponse(
                {"status": "error", "message": "Format tanggal/jam tidak valid (gunakan YYYY-MM-DD dan HH:MM)"},
                status=400,
            )

        start_local = datetime.datetime.combine(parsed_date, start_t, tzinfo=WIB)
        if end_t is None:
            end_local = datetime.datetime.combine(parsed_date, datetime.time.max, tzinfo=WIB)
        else:
            end_local = datetime.datetime.combine(
                parsed_date, end_t.replace(second=59, microsecond=999999), tzinfo=WIB
            )
        if end_local <= start_local:
            return JsonResponse(
                {"status": "error", "message": "Jam selesai harus lebih besar dari jam mulai"},
                status=400,
            )

        qs = qs.filter(timestamp__range=(start_local, end_local))
        start_label = start_local.strftime("%H%M")
        end_label = end_local.strftime("%H%M")
        filename = f"monitoring_energi_{date_param}_{start_label}-{end_label}.csv"
    else:
        filename = f"monitoring_energi_{now_local.strftime('%Y%m%d_%H%M%S')}.csv"

    min_v = get_current_threshold()
    log_meta = {"date": date_param or None, "start": start_param or None,
                "end": end_param or None, "compress": compress}

    # ---------- MODE FALLBACK: stream tanpa kompresi ----------
    if not compress:
        writer = csv.writer(_Echo())

        # Ambil baris pertama SEBELUM response dibuat: bila query gagal, error
        # tertangkap wrapper dan dikirim sebagai JSON (bukan halaman 500 polos).
        rows_iter = _iter_export_rows(qs, min_v)
        first_row = next(rows_iter, None)

        def stream():
            yield writer.writerow(CSV_HEADERS)
            if first_row is not None:
                yield writer.writerow(first_row)
            for row in rows_iter:
                yield writer.writerow(row)

        response = StreamingHttpResponse(stream(), content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        response["Cache-Control"] = "no-store"
        log_event("DOWNLOAD", "SUCCESS", f"File CSV '{filename}' dikirim (stream, tanpa kompresi)", log_meta)
        return response

    # ---------- MODE DEFAULT: gzip ----------
    buffer = io.BytesIO()
    rows_written = 0
    with gzip.GzipFile(fileobj=buffer, mode="wb", compresslevel=6) as gz:
        text = io.TextIOWrapper(gz, encoding="utf-8", newline="")
        writer = csv.writer(text)
        writer.writerow(CSV_HEADERS)
        for row in _iter_export_rows(qs, min_v):
            writer.writerow(row)
            rows_written += 1
        text.flush()
        text.detach()

    data = buffer.getvalue()
    response = HttpResponse(data, content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Content-Encoding"] = "gzip"
    response["Content-Length"] = str(len(data))
    response["Cache-Control"] = "no-store"
    response["X-Row-Count"] = str(rows_written)
    response["Access-Control-Expose-Headers"] = "X-Row-Count, Content-Disposition"

    log_event("DOWNLOAD", "SUCCESS",
              f"File CSV '{filename}' di-generate: {rows_written} baris, {round(len(data) / 1024, 1)} KB (gzip)",
              log_meta)
    return response


def export_csv(request):
    """Wrapper: error apa pun dikembalikan sebagai JSON (tampil di modal) + traceback di terminal."""
    try:
        return _export_csv_impl(request)
    except Exception as e:
        import traceback
        traceback.print_exc()
        log_event("DOWNLOAD", "ERROR", f"Export CSV gagal: {type(e).__name__}: {e}")
        return JsonResponse(
            {"status": "error", "message": f"{type(e).__name__}: {e}"},
            status=500,
        )


def get_settings_bulk():
    """
    Ambil semua setting yang dibutuhkan /api/latest/ dengan 1 query
    (sebelumnya 4x get_or_create tiap request). Nilai default dipakai bila belum ada.
    """
    stored = dict(
        SystemSetting.objects.filter(
            key__in=["voltage_threshold", "relay_control_mode", "load_name", "device_timeout_seconds"]
        ).values_list("key", "value")
    )

    def to_float(key, fallback):
        try:
            return float(stored.get(key, fallback))
        except (TypeError, ValueError):
            return fallback

    timeout = to_float("device_timeout_seconds", 60.0)
    return {
        "threshold": to_float("voltage_threshold", 24.0),
        "timeout": timeout if timeout > 0 else 60.0,
        "relay_mode": (stored.get("relay_control_mode") or "AUTO").strip() or "AUTO",
        "load_name": (stored.get("load_name") or "Beban").strip() or "Beban",
    }


def latest_data(request):
    now = timezone.now()
    cfg = get_settings_bulk()
    MAX_TIMEOUT_SECONDS = cfg["timeout"]
    current_threshold = cfg["threshold"]
    relay_mode = cfg["relay_mode"]

    plts = SensorData.objects.filter(system="PLTS").order_by("-timestamp").first()
    pltb = SensorData.objects.filter(system="PLTB").order_by("-timestamp").first()
    battery = (
        SensorData.objects.filter(system__in=["BATTERY", "BATERAI", "AKI", "SOC"])
        .order_by("-timestamp")
        .first()
    )

    # Record terbaru = yang paling baru di antara ketiganya (hemat 1 query dibanding order_by global)
    candidates = [r for r in (plts, pltb, battery) if r is not None]
    latest_record = max(candidates, key=lambda r: r.timestamp) if candidates else None

    is_online = False
    time_since_last_sec = None
    last_seen_at = None

    if latest_record:
        last_seen_at = timezone.localtime(latest_record.timestamp)
        time_since_last_sec = max(0.0, (now - latest_record.timestamp).total_seconds())
        is_online = time_since_last_sec <= MAX_TIMEOUT_SECONDS

    # online  : data baru diterima (<= timeout)
    # stale   : ada data, tetapi ESP32 sudah berhenti mengirim -> frontend tampilkan DATA TERAKHIR
    # no_data : belum pernah ada data
    if is_online:
        connection_state = "online"
    elif latest_record:
        connection_state = "stale"
    else:
        connection_state = "no_data"

    def seconds_since(dt):
        if not dt:
            return None
        return round(max(0.0, (now - dt).total_seconds()), 2)

    suhu_val = None
    if battery and getattr(battery, "suhu_beban", None) is not None:
        suhu_val = battery.suhu_beban
    elif plts and getattr(plts, "suhu_beban", None) is not None:
        suhu_val = plts.suhu_beban

    last_seen_iso = last_seen_at.isoformat() if last_seen_at else None

    data = {
        "is_online": is_online,
        "status": connection_state,
        "server_time": timezone.localtime(now).isoformat(),
        "last_seen": last_seen_iso,
        "last_connection": last_seen_iso,   # alias eksplisit: "last connected"
        "has_data": latest_record is not None,
        "timeout_seconds": MAX_TIMEOUT_SECONDS,
        "time_since_last_sec": round(time_since_last_sec, 2) if latest_record else None,
        "data_age_seconds": seconds_since(latest_record.timestamp) if latest_record else None,
        "PLTS": None,
        "PLTB": None,
        "BATTERY": None,
        "battery": None,
        "relay": None,
        "relay_mode": relay_mode,
        "suhu_beban": suhu_val,
        "min_voltage_threshold": current_threshold,
        "load_name": cfg["load_name"],
    }

    # Data terakhir selalu dikirim (walau stale) agar frontend bisa menampilkan "last data"
    if plts:
        data["PLTS"] = {
            "voltage": plts.voltage,
            "current": plts.current,
            "power": plts.power,
            "suhu_beban": getattr(plts, "suhu_beban", None),
            "age_seconds": seconds_since(plts.timestamp),
            "stale": (now - plts.timestamp).total_seconds() > MAX_TIMEOUT_SECONDS,
            "timestamp": timezone.localtime(plts.timestamp).isoformat(),
        }

    if pltb:
        data["PLTB"] = {
            "voltage": pltb.voltage,
            "current": pltb.current,
            "power": pltb.power,
            "age_seconds": seconds_since(pltb.timestamp),
            "stale": (now - pltb.timestamp).total_seconds() > MAX_TIMEOUT_SECONDS,
            "timestamp": timezone.localtime(pltb.timestamp).isoformat(),
        }

    if battery:
        soc_val = battery.soc
        # soc tersimpan 0 bila ESP32 tidak mengirim SOC -> biarkan frontend menghitung dari tegangan
        percentage = min(100.0, max(0.0, soc_val)) if (soc_val is not None and soc_val > 0) else None
        battery_data = {
            "voltage": battery.voltage,
            "current": battery.current,
            "power": battery.power,
            "soc": soc_val,
            "percentage": percentage,
            "suhu_beban": suhu_val,
            "age_seconds": seconds_since(battery.timestamp),
            "stale": (now - battery.timestamp).total_seconds() > MAX_TIMEOUT_SECONDS,
            "timestamp": timezone.localtime(battery.timestamp).isoformat(),
        }
        data["BATTERY"] = battery_data
        data["battery"] = battery_data

    # State relay
    if relay_mode == "RELAY1_PLTS":
        data["relay"] = 0
    elif relay_mode == "RELAY2_PLTB":
        data["relay"] = 1
    elif relay_mode == "STANDBY":
        data["relay"] = -1
    else:
        plts_v = data["PLTS"]["voltage"] if data["PLTS"] else 0.0
        pltb_v = data["PLTB"]["voltage"] if data["PLTB"] else 0.0
        plts_siap = plts_v >= current_threshold
        pltb_siap = pltb_v >= current_threshold

        if plts_siap and pltb_siap:
            relay_status = 0 if plts_v >= pltb_v else 1
        elif plts_siap:
            relay_status = 0
        elif pltb_siap:
            relay_status = 1
        else:
            relay_status = None
        data["relay"] = relay_status

    return JsonResponse(data)