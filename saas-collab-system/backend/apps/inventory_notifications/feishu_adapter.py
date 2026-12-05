"""Reuse the configured Feishu app and per-recipient deterministic message UUID."""
from django.conf import settings
from django.core.exceptions import ValidationError

def resolve_target(item):
    import hashlib,json
    from apps.integrations.models import FeishuConnection, FeishuIdentity
    user=item.recipient
    connection=FeishuConnection.objects.filter(tenant_id=user.tenant_id,enabled=True).first()
    identity=FeishuIdentity.objects.filter(tenant_id=user.tenant_id,user_id=user.pk,status='active').first()
    if not connection or not identity or not identity.open_id:
        raise ValidationError('飞书应用未启用或接收人尚未绑定飞书')
    digest=hashlib.sha256(json.dumps([user.tenant_id,user.pk,getattr(connection,'domain','feishu'),connection.app_id,identity.open_id],separators=(',',':')).encode()).hexdigest()
    return connection,identity,digest


def send_delivery(item, title, path):
    if not getattr(settings, "INVENTORY_REMINDERS_ENABLED", False):
        raise ValidationError("库存提醒自动发送尚未启用")
    from apps.integrations.feishu_delivery import FeishuMessageService, card
    connection,identity,digest=resolve_target(item)
    if not item.provider_target_digest or item.provider_target_digest!=digest:
        raise ValidationError('飞书应用或接收人绑定已变化，本次推送已阻止')
    payload=item.report.payload
    text=(f"国家：{', '.join(payload.get('country_codes',[])) or '全部国家'}\n"
          f"有库存无销售SKU：{payload['sku_count']} 个\n库存数量：{payload['on_hand']}\n"
          f"数据时间：{payload.get('data_as_of') or payload.get('as_of') or '—'}\n"
          '点击查看本次报表，可按指定接收人权限查看及导出。')
    content=card(title,text,path)
    return FeishuMessageService().send(connection,identity.open_id,'interactive',content,
        f'inventory-reminder:{item.report_id}:{item.recipient_id}:feishu')
