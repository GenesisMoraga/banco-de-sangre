import pytest
from django.db import connection


@pytest.mark.django_db
def test_default_database_is_a_real_postgresql_17_server():
    assert connection.vendor == "postgresql"
    with connection.cursor() as cursor:
        cursor.execute("SELECT current_setting('server_version_num')::int")
        (server_version_num,) = cursor.fetchone()
    assert 170000 <= server_version_num < 180000
