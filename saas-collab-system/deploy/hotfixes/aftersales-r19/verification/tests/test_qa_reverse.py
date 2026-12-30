from concurrent.futures import ThreadPoolExecutor
from threading import Event
from datetime import timedelta
from unittest.mock import Mock
import pytest
from django.db import connection,connections,transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from apps.sales_management import aftersales as a, aftersales_api as api, tasks
from tests.test_order_aftersales import case_data

@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize('decision',['lost','waived','extend'])
@pytest.mark.parametrize('worker',['sync','control','conflict'])
def test_reverse(case_data,decision,worker):
    assert connection.vendor=='mysql'
    user,_,_,case=case_data
    case.pending_since=timezone.now()-timedelta(days=16)
    case.due_at=a.calendar_deadline(case.pending_since)
    case.lookup_state='matched'
    case.last_checked_at=timezone.now()
    case.save()
    started=Event()
    def submit():
        api.TimeoutReview().post(Mock(user=user,data={'expected_version':case.version,'decision':decision,'reason':'test','days':7}),case.source_key)
    def post():
        try:
            connection.ensure_connection()
            started.set()
            if worker=='conflict':
                with pytest.raises(ValidationError):submit()
            else:submit()
        finally:connections.close_all()
    with ThreadPoolExecutor(1) as pool:
        with transaction.atomic():
            a.AftersalesCase.objects.select_for_update().get(pk=case.pk)
            f=pool.submit(post)
            assert started.wait(5)
            import time
            time.sleep(.15)
            assert not f.done()
            if worker=='control':tasks.dispatch_aftersales_sync.run()
            else:a.record_lookup(case.pk,'conflict' if worker=='conflict' else 'matched')
        f.result(timeout=8)
    case.refresh_from_db()
    assert case.return_status==('review' if worker=='conflict' else dict(lost='failed',waived='waived',extend='pending')[decision])
    assert a.OperationLog.objects.filter(action='return_timeout_reviewed',object_id=str(case.pk)).count()==int(worker!='conflict')
