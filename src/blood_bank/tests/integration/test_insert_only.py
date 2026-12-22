"""#11: the event log is append-only and a request's recorded outcome is immutable (R6).

The public ORM paths that could change or delete a stored row are covered. Raw SQL, migrations,
TRUNCATE and Django's private APIs are not protected (plan section 3).
"""

import pytest
from django.db import IntegrityError, transaction

from blood_bank.models import BloodRequest, BloodUnitEvent, InsertOnlyError
from blood_bank.tests.builders import AT, create_event, create_request, create_unit

pytestmark = pytest.mark.django_db

# An insert-only row and a field that can change without breaking any constraint.
ROWS = {
    "event": (create_event, "note", "changed"),
    "request": (create_request, "patient_id", "PAC-999"),
}


@pytest.fixture(params=ROWS)
def stored(request):
    """A stored row, the field the test tries to change, the new value and the original one."""
    create, field, new_value = ROWS[request.param]
    row = create()
    return row, field, new_value, getattr(row, field)


def assert_unchanged(row, field, original):
    assert getattr(type(row).objects.get(pk=row.pk), field) == original


def new_instance_with_the_same_key(row, **changes):
    values = {field.attname: getattr(row, field.attname) for field in row._meta.concrete_fields}
    return type(row)(**(values | changes))


def test_new_rows_are_inserted(stored):
    row, _, _, _ = stored
    assert type(row).objects.filter(pk=row.pk).exists()


def test_new_events_can_be_inserted_in_bulk():
    unit = create_unit()
    event = {"to_status": "available", "reason": "donation_registered", "occurred_at": AT}
    events = [BloodUnitEvent(unit=unit, **event) for _ in range(2)]
    BloodUnitEvent.objects.bulk_create(events)
    assert unit.events.count() == 2


def test_a_stored_row_cannot_be_saved_again(stored):
    row, field, new_value, original = stored
    setattr(row, field, new_value)
    with pytest.raises(InsertOnlyError):
        row.save()
    assert_unchanged(row, field, original)


def test_a_new_instance_with_a_stored_key_does_not_overwrite_it(stored):
    """Django would UPDATE a row whose key a new instance carries, unless forced to INSERT."""
    row, field, new_value, original = stored
    duplicate = new_instance_with_the_same_key(row, **{field: new_value})
    with pytest.raises(IntegrityError), transaction.atomic():
        duplicate.save()
    assert_unchanged(row, field, original)


def test_a_stored_row_cannot_be_deleted(stored):
    row, _, _, _ = stored
    with pytest.raises(InsertOnlyError):
        row.delete()
    assert type(row).objects.filter(pk=row.pk).exists()


def test_a_queryset_cannot_update_rows(stored):
    row, field, new_value, original = stored
    with pytest.raises(InsertOnlyError):
        type(row).objects.filter(pk=row.pk).update(**{field: new_value})
    assert_unchanged(row, field, original)


def test_a_queryset_cannot_delete_rows(stored):
    row, _, _, _ = stored
    with pytest.raises(InsertOnlyError):
        type(row).objects.filter(pk=row.pk).delete()
    assert type(row).objects.filter(pk=row.pk).exists()


def test_rows_cannot_be_updated_in_bulk(stored):
    row, field, new_value, original = stored
    setattr(row, field, new_value)
    with pytest.raises(InsertOnlyError):
        type(row).objects.bulk_update([row], [field])
    assert_unchanged(row, field, original)


def test_a_bulk_insert_cannot_update_conflicting_rows(stored):
    row, field, new_value, original = stored
    duplicate = new_instance_with_the_same_key(row, **{field: new_value})
    with pytest.raises(InsertOnlyError):
        type(row).objects.bulk_create(
            [duplicate],
            update_conflicts=True,
            unique_fields=[row._meta.pk.name],
            update_fields=[field],
        )
    assert_unchanged(row, field, original)


def test_update_or_create_cannot_update_a_stored_row(stored):
    row, field, new_value, original = stored
    with pytest.raises(InsertOnlyError):
        type(row).objects.update_or_create(pk=row.pk, defaults={field: new_value})
    assert_unchanged(row, field, original)


def test_related_managers_are_protected_too():
    event = create_event()
    with pytest.raises(InsertOnlyError):
        event.unit.events.update(note="changed")
    request = create_request()
    with pytest.raises(InsertOnlyError):
        request.facility.requests.all().delete()
    assert BloodUnitEvent.objects.get(pk=event.pk).note == ""
    assert BloodRequest.objects.filter(pk=request.pk).exists()
