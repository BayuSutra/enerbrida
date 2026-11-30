# Cara Simulasi Dashboard Enerbrida

Simulator ini mengirim data sensor palsu ke broker MQTT, sama seperti ESP32.
Dengan begitu seluruh kondisi website bisa diuji tanpa hardware.

## 1. Siapkan 3 terminal

Jalankan dari folder project (`monitoring_energi`):

**Terminal 1 - penerima MQTT (wajib):**
```powershell
python manage.py mqtt_subscriber
```

**Terminal 2 - website:**
```powershell
python manage.py runserver
```

**Terminal 3 - simulator:**
```powershell
python simulator.py sequence
```

Buka website di browser: `http://127.0.0.1:8000/`

> Kalau `mqtt_subscriber` tidak jalan, data dari simulator tidak akan masuk ke database.

## 2. Daftar skenario

| Perintah | Yang diuji |
|---|---|
| `python simulator.py` | Online terus-menerus |
| `python simulator.py normal --duration 30` | Online selama 30 detik lalu berhenti |
| `python simulator.py blip` | Putus-nyambung singkat (semua jeda < 1 menit) |
| `python simulator.py outage` | Online → mati > 1 menit → pulih |
| `python simulator.py no-data --duration 90` | Tidak mengirim data sama sekali |
| `python simulator.py standby` | Tegangan rendah, ATS standby |
| `python simulator.py relay` | Bergantian PLTS / PLTB / standby |
| `python simulator.py sequence` | Demo lengkap semua kondisi (± 4–5 menit) |

## 3. Data lengkap yang dikirim

Simulator mengirim payload yang sama dengan firmware ESP32, termasuk suhu dan data lain:

**PLTS**
```
device_id, system, voltage, current, power,
pv_voltage, pv_current, pv_power,
batt_voltage, batt_current, batt_soc, batt_temp,
dev_temp, suhu_beban, energy_today, energy_total,
relay, threshold
```

**PLTB**
```
device_id, system, voltage, current, power, relay, threshold
```

**BATTERY**
```
device_id, system, voltage, current, power, soc, temp, relay
```

Untuk melihat JSON lengkap yang benar-benar dikirim:
```powershell
python simulator.py normal --duration 10 --show-payload
```

Untuk mengubah threshold yang dikirim di payload:
```powershell
python simulator.py normal --threshold 24
```

## 4. Hasil yang seharusnya terlihat

| Kondisi | Status di website | Angka sensor | Animasi |
|---|---|---|---|
| Data baru (≤ 1 menit) | **Online** (hijau) | Terisi | Jalan |
| Jeda singkat < 1 menit | Tetap **Online** | Data terakhir tetap tampil | Tetap jalan |
| Tidak ada data > 1 menit | **ESP32 Offline** (merah) | `0.00` / `--` | Berhenti |
| Server Django mati | **Server offline** setelah ±15 detik | Data terakhir bertahan sampai 1 menit, lalu `0.00` / `--` | Berhenti setelah 1 menit |
| Belum ada data sama sekali | **ESP32 Offline** | `0.00` / `--` | Berhenti |

## 5. Alur skenario `sequence`

1. **20 detik pertama** → website harus **Online**.
2. **Putus-nyambung** (jeda 10, 20, 10 detik) → website **tidak boleh** berubah offline karena total jeda masih di bawah 1 menit.
3. **Mati 75 detik** → pada 60 detik pertama data terakhir masih tampil; setelah lewat 60 detik website menjadi **ESP32 Offline**, semua angka nol/`--`, dan animasi berhenti.
4. **Kirim data lagi 20 detik** → website harus pulih ke **Online**.
5. **Mati 70 detik** → kembali offline total.
6. **Kirim data 15 detik terakhir** → pulih online.

## 6. Menguji "Server offline"

MQTT hanya menguji perangkat. Untuk menguji server Django mati:

1. Buka website.
2. Hentikan `runserver` (CTRL+C) saat data masih online.
3. Setelah ±15 detik, status berubah menjadi **Server offline**.
4. Data terakhir masih tampil sampai 1 menit, lalu ikut dimatikan.

## 7. Pengaturan waktu

Batas 1 menit bisa diubah lewat tabel `SystemSetting`:

| Key | Nilai default | Arti |
|---|---|---|
| `device_timeout_seconds` | `60` | Batas waktu data dianggap masih valid (detik) |

Contoh lewat Django shell:
```powershell
python manage.py shell -c "from monitoring.models import SystemSetting; s,_=SystemSetting.objects.get_or_create(key='device_timeout_seconds'); s.value='60'; s.save()"
```
