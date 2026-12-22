import uuid
from unittest.mock import patch
import pytest
from tests.test_discounts import shop, item, activity, request_for
from apps.discounts.services import run_batch


from apps.discounts.provider import TikTokReadThrottled, PlatformFailure
from apps.discounts.models import StoreLease

@pytest.mark.parametrize("mode",["initial","chunk","exhausted","readback","write","changed_after_wait","auth_change","partial","cross_chunk"])
def test_limit(shop,mode,django_capture_on_commit_callbacks):
    platform="tiktok"

    from types import SimpleNamespace
    from apps.discounts.provider import DiscountAdapter
    from apps.discounts.direct import enqueue
    from apps.discounts.serializers import PreviewSerializer

    user,store,_=shop
    store.platform.platform_type=platform
    store.platform.save()
    act=activity(store,platform=platform)
    data=request_for(store,act)
    serializer=PreviewSerializer(data=data)
    serializer.is_valid(raise_exception=True)
    with patch('apps.discounts.direct.authorization',return_value=SimpleNamespace(pk=1)),patch("apps.discounts.services.queue") as queue,patch("apps.discounts.services.DiscountAdapter") as factory,patch.object(DiscountAdapter,'call',side_effect=AssertionError("no network")):
        with django_capture_on_commit_callbacks(execute=True):
            batch=enqueue(user,platform,serializer.validated_data,uuid.uuid4(),[8])
        fake=factory.return_value
        fake.platform=platform
        meta=dict(external_id="100",status="ongoing",kind="FIXED_PRICE",product_level="VARIATION",name="1",start=None,end=None)
        row=item()
        fake.call.return_value={"products":[{"id":"1","skus":[{"id":"2","seller_sku":"ABC-black-L"}]}],"total_count":1}
        fake.detail_for_targets.return_value=(meta,[row])
        with django_capture_on_commit_callbacks(execute=True):
            run_batch(batch.pk)
        batch.refresh_from_db()
        target=batch.attempts.get()
        assert batch.source=="quick", (batch.message,target.message)
        assert target.target["rows"]==[8]
        throttle=TikTokReadThrottled("HTTP 429")
        normal=(meta,[row])
        result=(meta,[target.target["after"]])
        fake.write_prices.return_value=set()
        queue.reset_mock()
        if mode=="cross_chunk":
            from apps.discounts.services import execute_price_group
            before, after = [row], [target.target["after"]]
            for i in range(3, 23):
                before.append(dict(row, sku_id=str(i)))
                after.append(dict(target.target["after"], sku_id=str(i)))
                batch.attempts.create(store=store, status="queued", target=dict(
                    target.target, sku_id=str(i), before=before[-1], after=after[-1]))
            normal, result = (meta, before), (meta, after[:20] + before[20:])
            def run(*reads):
                fake.detail_for_targets.side_effect = reads
                return execute_price_group(fake, list(batch.attempts.filter(status="queued").order_by("pk")))
            assert run(throttle)[0] == 60
            assert run(normal, normal, result, throttle)[0] == 120
            assert batch.attempts.filter(status="succeeded").count() == 20
            assert run(throttle) is None
            assert batch.attempts.filter(status="failed").count() == 1
            assert fake.write_prices.call_count == 1
            return
        if mode=="partial":
            saved=batch.attempts.create(store=store,status="succeeded",target=target.target)
            uncertain=batch.attempts.create(store=store,status="uncertain",target=target.target)
        if mode=="readback" or mode=="write":
            fake.detail_for_targets.side_effect=[normal,normal,throttle]
            if mode=="write":
                fake.write_prices.side_effect=PlatformFailure("unknown",uncertain=True)
            run_batch(batch.pk)
            target.refresh_from_db()
            assert target.status=="uncertain" and fake.write_prices.call_count==1 and not queue.called
            return
        for step in range(3 if mode=="exhausted" else 1):
            fake.detail_for_targets.side_effect=[normal,throttle] if mode=="chunk" else [throttle]
            with django_capture_on_commit_callbacks(execute=True):
                run_batch(batch.pk)
            target.refresh_from_db()
            batch.refresh_from_db()
            assert not fake.write_prices.called
            assert not StoreLease.objects.filter(batch=batch).exists()
            if step==2:
                assert target.status==batch.status=="failed" and queue.call_count==2
                return
            assert target.status==batch.status=="queued" and "429" in target.message
            assert queue.call_args.kwargs["countdown"]==[60,120][step]
        fake.detail_for_targets.side_effect=[(meta,[dict(row,seller_sku="CHANGED")])] if mode=="changed_after_wait" else [normal,normal,result]
        if mode=="auth_change":
            with patch("apps.discounts.direct.authorization",return_value=SimpleNamespace(pk=999)):
                run_batch(batch.pk)
            assert not fake.write_prices.called
            return
        run_batch(batch.pk)
        target.refresh_from_db()
        assert target.status==("changed" if mode=="changed_after_wait" else "succeeded"),target.message
        assert fake.write_prices.call_count==(0 if mode=="changed_after_wait" else 1)
        if mode=="partial":
            saved.refresh_from_db()
            uncertain.refresh_from_db()
            assert saved.status=="succeeded" and uncertain.status=="uncertain"
