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
@pytest.mark.parametrize('worker',['sync','control','duplicate'])
def test_lock(case_data,decision,worker):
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
    def concurrent():
        try:
            connection.ensure_connection()
            started.set()
            if worker=='sync':a.record_lookup(case.pk,'not_found')
            elif worker=='control':tasks.dispatch_aftersales_sync.run()
            else:
                with pytest.raises(ValidationError):submit()
        finally:connections.close_all()
    from unittest.mock import patch
    from threading import get_ident
    main=get_ident()
    calls=[]
    def hold(*args,**kwargs):
        if get_ident()==main and not calls:
            calls.append(pool.submit(concurrent))
            assert started.wait(5)
            import time
            time.sleep(.15)
            assert not calls[0].done()
        return a.refresh_case(*args,**kwargs)
    with ThreadPoolExecutor(1) as pool, patch.object(api,'refresh_case',side_effect=hold):
        submit()
        calls[0].result(timeout=8)
    case.refresh_from_db()
    assert case.return_status==dict(lost='failed',waived='waived',extend='pending')[decision]
    assert case.version==2
    assert a.OperationLog.objects.filter(action='return_timeout_reviewed',object_id=str(case.pk)).count()==1
