from django.apps import AppConfig
from django.db.backends.signals import connection_created


def _tune_sqlite(sender, connection, **kwargs):
    """
    Dijalankan setiap koneksi SQLite baru dibuat (proses web DAN proses MQTT subscriber).

    - WAL            : pembaca (dashboard, export CSV) tidak memblokir penulis (MQTT) dan sebaliknya.
    - synchronous    : NORMAL aman untuk WAL dan jauh lebih cepat dari FULL.
    - busy_timeout   : tunggu sampai 30 detik jika database sedang dikunci, bukan langsung error.
    """
    if connection.vendor != "sqlite":
        return
    cursor = connection.cursor()
    cursor.execute("PRAGMA journal_mode=WAL;")
    cursor.execute("PRAGMA synchronous=NORMAL;")
    cursor.execute("PRAGMA busy_timeout=30000;")


class MonitoringConfig(AppConfig):
    name = 'monitoring'

    def ready(self):
        connection_created.connect(_tune_sqlite)