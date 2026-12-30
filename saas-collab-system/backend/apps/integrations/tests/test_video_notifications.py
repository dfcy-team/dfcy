import base64
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest.mock import Mock

from django.contrib.auth.hashers import make_password
from django.db import close_old_connections, connection, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from apps.accounts.models import CustomUser
from apps.tenants.models import Tenant
from apps.integrations.feishu_delivery import execute_delivery
from apps.integrations.models import (
    FeishuConnection, FeishuDelivery, FeishuIdentity, FeishuOperation,
    InternalAPIClient, VideoNotification, VideoSubmitterBinding,
)
from apps.integrations.serializers import VIDEO_GRANT, VIDEO_SOURCE
from apps.integrations.video_notice_contract import NoticeError, TEMPLATES
from apps.integrations.video_notice_delivery import VideoSender

ROOT = "/api/internal/integrations/"
SEND = ROOT + "feishu/video-notifications/"
BIND = ROOT + "feishu/video-bindings/"
CLIENTS = ROOT + "internal-api-clients/"


def auth(client_id, secret):
    return "Basic " + base64.b64encode(f"{client_id}:{secret}".encode()).decode()


def sample(**kwargs):
    return dict({
        "dry_run": False, "event_id": str(uuid.uuid4()), "incident_id": str(uuid.uuid4()),
        "event_type": "gmv_not_collected", "phase": "opened", "video_user_id": "42",
        "first_seen_at": "2026-12-24T00:00:00Z", "occurred_at": "2026-12-24T08:35:00+08:00",
        "shop_code": "DEMO", "advertiser_id": "7651940537888440327", "campaign_id": "1876752725083330",
        "accounts": [{"handle": "@test_a", "count": 6}], "affected_count": 6,
        "examples": [{"task_id": "demo-001", "vid": "abc-123", "product_id": "1735320540349826559"}],
        "evidence": "possible_missing", "detail_path": "/tiktok-upload",
    }, **kwargs)


class SummaryTests(TransactionTestCase):
    def test_summary(self):
        from apps.integrations.video_notice_contract import REQUIRED, render, validate

        body = {k: v for k, v in sample().items() if k in REQUIRED}
        body.update(shop_code="SUMMARY", event_type="video_summary", note="请核对原计划", test=True,
                    items=[dict(owner="42", handle="test_a", shop="TKKJ3PH", product="123",
                                post=str(n), vid=f"test-{n}", type="gmv_not_collected" if n > 1
                                else "temporary_error") for n in range(1, 7)])
        validate(body)
        for label in ("测试", "请核对原计划", "作品 ID 1", "菲律宾跨境3号店｜商品 123｜@test_a 5 条"):
            self.assertIn(label, render(body))
        for change in ({"owner": "43"}, {"post": "2"}, {"handle": "other"}):
            with self.assertRaises(NoticeError):
                validate(dict(body, items=[dict(body["items"][0], **change), *body["items"][1:]]))
        for change in ({"note": "https://example.com"}, {"open_id": "x"}, {"test": "true"}):
            with self.assertRaises(NoticeError):
                validate(dict(body, **change))
        self.assertNotIn("补挂", render(dict(body, phase="resolved")))


class Fixture:
    def setUp(self):
        super().setUp()
        self.tenant = Tenant.objects.create(code="video", name="Video")
        self.other = Tenant.objects.create(code="other", name="Other")
        self.admin = self.person("admin", True)
        self.a, self.b = self.person("a"), self.person("b")
        self.web = APIClient()
        self.web.force_authenticate(self.admin)
        self.app = FeishuConnection.objects.create(tenant=self.tenant, created_by=self.admin,
            updated_by=self.admin, enabled=True, app_id="cli_demo", app_secret_ref="placeholder")
        self.program = self.make_client(self.tenant)
        self.api = APIClient()
        self.api.credentials(HTTP_AUTHORIZATION=auth(self.program.client_id, "placeholder"))
        self.bind("42", self.a)
        self.sender = Mock()
        self.sender.send.return_value = "om_demo"

    def make_client(self, tenant):
        return InternalAPIClient.objects.create(tenant=tenant, name=VIDEO_SOURCE, resources=VIDEO_GRANT,
            caller_type="internal_system", client_id=f"demo_{tenant.pk}", secret_hash=make_password("placeholder"),
            status="active", approval_status="approved", allowed_cidrs=["127.0.0.1/32"],
            created_by=self.admin, updated_by=self.admin)

    def person(self, username, admin=False):
        person = CustomUser.objects.create_user(username=username, full_name="同名",
            user_type="internal", tenant=self.tenant, is_superuser=admin)
        FeishuIdentity.objects.create(tenant=self.tenant, user=person, open_id="ou_" + username)
        return person

    def bind(self, vid, user):
        body = {"action": "inspect", "video_user_id": vid, "system_user_id": user.pk}
        response = self.web.post(BIND, body, format="json")
        self.assertEqual(response.status_code, 200, response.content)
        body.update(action="bind", confirmation=response.json()["data"]["confirmation"])
        response = self.web.post(BIND, body, format="json")
        self.assertEqual(response.status_code, 200, response.content)

    def post(self, body, status=202):
        result = self.api.post(SEND, body, format="json")
        self.assertEqual(result.status_code, status, result.content)
        if status >= 400:
            self.assertIn("request_id", result.json())
            return result.json()["error"]["code"]
        return result.json()["data"]

    def state(self, body, status=200):
        result = self.api.get(SEND + body["event_id"] + "/")
        self.assertEqual(result.status_code, status, result.content)
        return result.json().get("data")

    def deliver(self, body):
        delivery_id = VideoNotification.objects.get(tenant=self.tenant, event_id=body["event_id"]).delivery_id
        return execute_delivery(delivery_id, service=self.sender)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class VideoTests(Fixture, APITestCase):
    def test_standard_client_lifecycle_and_no_scope_mixing(self):
        self.program.delete()
        payload = dict(name=VIDEO_SOURCE, caller_type="internal_system", resources=[VIDEO_SOURCE],
                       allowed_cidrs=["127.0.0.1/32"], rate_limit_per_minute=60, page_size_limit=100)
        for changes in ({"resources": [VIDEO_SOURCE, "products"]}, {"allow_sso_login": True},
                        {"name": "normal-client"}):
            self.assertEqual(self.web.post(CLIENTS, {**payload, **changes}, format="json").status_code, 400)
        result = self.web.post(CLIENTS, payload, format="json")
        self.assertEqual(result.status_code, 201, result.content)
        created = result.json()["data"]
        path = CLIENTS + str(created["id"]) + "/"
        self.api.credentials(HTTP_AUTHORIZATION=auth(created["client_id"], created["client_secret"]))
        self.post(sample(), 401)
        self.web.force_authenticate(self.person("reviewer", True))
        self.assertEqual(self.web.post(path + "review/", {"decision": "approve"}, format="json").status_code, 200)
        self.assertEqual(self.web.post(path + "status/", {"status": "active"}, format="json").status_code, 200)
        self.post(sample(dry_run=True), 200)
        self.assertEqual(self.web.patch(path, {"resources": ["products"]}, format="json").status_code, 400)
        result = self.web.post(path + "rotate/", {"operation_id": "test"}, format="json")
        self.assertEqual(result.status_code, 200)
        self.post(sample(), 401)

    def test_dry_run_no_queue_or_key_and_templates(self):
        count = FeishuOperation.objects.count()
        for kind in TEMPLATES:
            body = sample(event_type=kind, dry_run=True)
            if kind == "gmv_account_missing":
                body["evidence"] = "confirmed"
            if not kind.startswith("gmv_"):
                for k in ("advertiser_id", "campaign_id", "evidence", "examples"):
                    del body[k]
            result = self.post(body, 200)
            self.assertEqual(result["recipient_masked"], "同*")
            self.assertNotIn("ou_a", str(result))
            self.assertIn("公司内网", result["preview"])
            if kind == "gmv_not_collected":
                self.assertIn("疑似未勾选", result["preview"])
            if kind == "upload_unknown":
                self.assertIn("切勿直接重发", result["preview"])
        self.assertFalse(FeishuDelivery.objects.exists())
        self.assertFalse(VideoNotification.objects.exists())
        self.assertEqual(FeishuOperation.objects.count(), count)
        self.assertFalse(self.post({**body, "dry_run": False})["deduplicated"])

    def test_strict_input(self):
        body = sample()
        for bad in ({"open_id": "ou_other"}, {"card": {}}, {"chat_id": "other"}, {"text": "custom"},
                    {"event_type": "gmv_account_missing", "evidence": "possible_missing"},
                    {"tenant_id": self.other.pk}, {"dry_run": "false"}, {"video_user_id": 42},
                    {"affected_count": 7}, {"accounts": [{"handle": "@a", "count": True}]},
                    {"advertiser_id": 10}, {"campaign_id": ""}, {"detail_path": "https://example.org"},
                    {"examples": [{"vid": "a"}] * 4}, {"occurred_at": "2026-12-24T00:00:10"},
                    {"phase": []}, {"event_id": "not-an-id"}, {"shop_code": "a\nb"},
                    {"accounts": [{"handle": "@a", "count": 3}, {"handle": "A", "count": 3}]}):
            self.assertEqual(self.post({**body, **bad}, 422), "INVALID_REQUEST", bad)
        del body["dry_run"]
        self.post(body, 422)
        self.assertFalse(FeishuDelivery.objects.exists())

    def test_other_tenant_and_source(self):
        body = sample()
        self.post(body)
        other = self.make_client(self.other)
        self.api.credentials(HTTP_AUTHORIZATION=auth(other.client_id, "placeholder"))
        self.state(body, 404)
        self.assertEqual(self.post(body, 422), "VIDEO_USER_UNMAPPED")
        other.resources = {"products": ["id"]}
        other.save()
        self.post(body, 403)
        self.state(body, 403)
        self.api.credentials(HTTP_AUTHORIZATION="Bearer placeholder")
        self.post(body, 401)
        self.assertNotEqual(self.api.post(BIND, {}, format="json").status_code, 200)

    def test_limit_and_source_address(self):
        self.program.rate_limit_per_minute = 1
        self.program.save()
        body = sample(dry_run=True)
        self.assertEqual(self.api.post(SEND, body, format="json", REMOTE_ADDR="192.0.2.1").status_code, 401)
        self.post(body, 200)
        result = self.api.post(SEND, body, format="json")
        self.assertEqual(result.status_code, 429)
        self.assertIn("Retry-After", result)

    def test_exact_owner_replay_receipts_and_isolation(self):
        self.bind("43", self.b)
        first = sample()
        second = sample(video_user_id="43", accounts=[{"handle": "@another", "count": 6}])
        accepted = self.post(first)
        self.assertEqual(accepted["status"], "queued")
        log = FeishuOperation.objects.get(pk=accepted["operation_id"]).masked_detail
        self.assertEqual((log["source"], log["event_id"]), (VIDEO_SOURCE, first["event_id"]))
        self.assertNotIn("open_id", log)
        self.assertEqual(self.post(first)["operation_id"], accepted["operation_id"])
        self.assertEqual(self.post({**first, "video_user_id": "43"}, 409), "IDEMPOTENCY_CONFLICT")
        self.assertEqual(self.post({**first, "event_id": str(uuid.uuid4())}, 409), "PHASE_CONFLICT")
        self.post(second)
        for body, recipient, expected, forbidden in [(first, "ou_a", "@test_a", "@another"),
                                                       (second, "ou_b", "@another", "@test_a")]:
            self.assertEqual(self.deliver(body), "success")
            args = self.sender.send.call_args.args
            self.assertEqual(args[1], recipient)
            self.assertIn(expected, args[3]["text"])
            self.assertNotIn(forbidden, args[3]["text"])
            self.assertEqual(self.state(body)["message_id"], "om_demo")
            self.assertEqual(self.post(body)["status"], "sent")
            self.assertNotIn("read", self.state(body))
            self.deliver(body)
        self.assertEqual(self.sender.send.call_count, 2)

    def test_no_fallback_or_ambiguous_binding(self):
        self.assertEqual(self.post(sample(video_user_id="55"), 422), "VIDEO_USER_UNMAPPED")
        FeishuIdentity.objects.filter(user=self.b).update(open_id="ou_a")
        self.assertEqual(self.post(sample(), 422), "IDENTITY_AMBIGUOUS")
        FeishuIdentity.objects.filter(user=self.a).update(status="disabled")
        self.assertEqual(self.post(sample(), 422), "FEISHU_UNBOUND")
        self.a.is_active = False
        self.a.save()
        self.assertEqual(self.post(sample(), 422), "USER_DISABLED")
        self.assertFalse(FeishuDelivery.objects.exists())

    def test_admin_confirmation_and_binding_changes(self):
        first = sample()
        self.post(first)
        payload = {"video_user_id": "42", "system_user_id": self.b.pk, "action": "bind"}
        self.assertEqual(self.web.post(BIND, payload, format="json").status_code, 400)
        self.bind("42", self.b)
        self.assertEqual(self.deliver(first), "skipped")
        self.assertEqual(self.state(first)["error_code"], "BINDING_CHANGED")
        second = sample()
        self.post(second)
        self.web.post(BIND, {**payload, "action": "disable"}, format="json")
        self.assertEqual(self.deliver(second), "skipped")
        self.assertEqual(VideoSubmitterBinding.objects.get().version, 3)
        self.sender.send.assert_not_called()

    def test_app_replaced_after_submit(self):
        body = sample()
        self.post(body)
        self.app.app_id = "cli_changed"
        self.app.save()
        self.assertEqual(self.deliver(body), "skipped")
        self.sender.send.assert_not_called()

    def test_close_before_open_or_before_worker(self):
        for close_first in (True, False):
            opening = sample()
            closed = sample(phase="resolved", incident_id=opening["incident_id"])
            if not close_first:
                self.post(opening)
            self.assertEqual(self.post(closed)["status"], "skipped")
            if close_first:
                self.post(opening)
            self.assertEqual(self.state(opening)["status"], "skipped")
            self.assertTrue(self.post(closed)["deduplicated"])
            self.deliver(opening)
            self.deliver(closed)
        self.sender.send.assert_not_called()

    def test_recovery_cancels_reminder(self):
        opening = sample()
        self.post(opening)
        self.deliver(opening)
        reminder = sample(phase="reminder", incident_id=opening["incident_id"])
        closed = sample(phase="resolved", incident_id=opening["incident_id"])
        self.post(reminder)
        self.post(closed)
        self.assertEqual(self.deliver(reminder), "skipped")
        self.assertEqual(self.deliver(closed), "success")
        self.assertEqual(self.sender.send.call_count, 2)
        self.assertNotIn("疑似", self.sender.send.call_args.args[3]["text"])

    def test_timeout_never_resends_and_no_orphan_recovery(self):
        body = sample()
        self.post(body)
        self.sender.send.side_effect = TimeoutError("private message")
        self.assertEqual(self.deliver(body), "unknown")
        self.deliver(body)
        self.assertNotIn("private", str(self.state(body)))
        closed = sample(phase="resolved", incident_id=body["incident_id"])
        self.post(closed)
        self.assertEqual(self.deliver(closed), "skipped")
        self.sender.send.assert_called_once()

    def test_definite_rate_limit_retries_same_provider_key(self):
        body = sample()
        self.post(body)
        self.sender.send.side_effect = [NoticeError("PROVIDER_BUSY", "限流", retryable=True), "om_ok"]
        self.assertEqual(self.deliver(body), "pending")
        FeishuDelivery.objects.update(next_attempt_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.deliver(body), "success")
        self.assertEqual(len({c.args[-1] for c in self.sender.send.call_args_list}), 1)

    def test_provider_errors_are_masked(self):
        for code, reason in ((230013, "BOT_OUT_OF_SCOPE"), (99991672, "BOT_PERMISSION_DENIED")):
            response = Mock()
            response.json.return_value = {"code": code, "msg": "not for public logs"}
            with self.assertRaises(NoticeError) as ctx:
                VideoSender._payload(response, "")
            self.assertEqual(ctx.exception.code, reason)
            self.assertNotIn("public", str(ctx.exception))

    def test_processing_crash_is_not_replayed(self):
        body = sample()
        self.post(body)
        row = FeishuDelivery.objects.get()
        row.operation.status = "processing"
        row.operation.save()
        row.lease_until = timezone.now() - timedelta(minutes=1)
        row.save()
        self.assertEqual(self.deliver(body), "unknown")
        self.sender.send.assert_not_called()

    def test_revoke_or_invalid_mapping_after_submit(self):
        first = sample()
        self.post(first)
        self.program.status = "disabled"
        self.program.save()
        self.assertEqual(self.deliver(first), "skipped")
        self.program.status = "active"
        self.program.save()
        second = sample()
        self.post(second)
        FeishuIdentity.objects.filter(user=self.a).update(open_id="ou_another")
        self.assertEqual(self.deliver(second), "skipped")
        self.sender.send.assert_not_called()

    def test_reminder_waits_for_initial_and_only_one_per_phase(self):
        first = sample()
        self.post(first)
        reminder = sample(incident_id=first["incident_id"], phase="reminder")
        self.post(reminder)
        self.assertEqual(self.deliver(reminder), "pending")
        self.assertEqual(self.deliver(first), "success")
        FeishuDelivery.objects.filter(operation__status="pending").update(next_attempt_at=timezone.now())
        self.assertEqual(self.deliver(reminder), "success")
        self.assertTrue(self.post(reminder)["deduplicated"])
        self.assertEqual(self.sender.send.call_count, 2)

    def test_recovery_during_open_send_waits_for_receipt(self):
        first = sample()
        closed = sample(incident_id=first["incident_id"], phase="resolved")
        self.post(first)
        def during_send(*args):
            self.post(closed)
            self.assertEqual(self.deliver(closed), "pending")
            return "om_done"
        self.sender.send.side_effect = during_send
        self.assertEqual(self.deliver(first), "success")
        self.sender.send.side_effect = None
        FeishuDelivery.objects.filter(operation__status="pending").update(next_attempt_at=timezone.now())
        self.assertEqual(self.deliver(closed), "success")
        self.assertEqual(self.sender.send.call_count, 2)


@override_settings(PASSWORD_HASHERS=["django.contrib.auth.hashers.MD5PasswordHasher"])
class VideoConcurrencyTests(Fixture, TransactionTestCase):
    def test_parallel_replay_one_receipt(self):
        if connection.vendor == "sqlite" and connection.is_in_memory_db():
            self.skipTest("Run on file-backed SQLite with transaction_mode=IMMEDIATE or MySQL")
        barrier = Barrier(2)
        body = sample()

        def post(_):
            close_old_connections()
            try:
                api = APIClient()
                api.credentials(HTTP_AUTHORIZATION=auth(self.program.client_id, "placeholder"))
                barrier.wait(timeout=10)
                result = api.post(SEND, body, format="json")
                return result.status_code, result.json()["data"]["operation_id"]
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(post, [1, 2])
        self.assertEqual(a[0], 202)
        self.assertEqual(a, b)
        self.assertEqual(FeishuDelivery.objects.count(), 1)
