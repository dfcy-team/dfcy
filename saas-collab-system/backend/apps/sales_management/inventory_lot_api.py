import hashlib
import json
from datetime import date
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from django.utils import timezone
from apps.masterdata.models import WarehouseMaster, CountrySiteMaster
from apps.products.models import ProductSKU
from apps.supply_chain.inbound_movements import COUNTRY_ZONES
from decimal import Decimal, InvalidOperation
from django.db import transaction
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView
from apps.common.responses import success_response
from apps.commerce.models import InventorySnapshot
from apps.permissions.api_permissions import DeclaredApplicationPermission, IsInternalUser
from .inventory_followup_api import InventoryWorkbenchMenuPermission
from .inventory_lot_models import InventoryLotEvidence

class InventoryLots(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = 'sales_management.view'
    write_permission_code = 'inventory.lot.manage'
    def get_permissions(self):
        return [InventoryWorkbenchMenuPermission()] if self.request.method in ('GET','HEAD','OPTIONS') else [IsInternalUser(), *super().get_permissions()]
    def get(self, request):
        params = request.query_params
        try:
            limit, offset = int(params.get('limit',20)), int(params.get('offset',0))
            if not 1 <= limit <= 100 or offset < 0: raise ValueError()
        except (ValueError,TypeError):
            raise ValidationError('分页参数无效。')
        from .inventory_dashboard_access import resolve_inventory_access, visible_lot_evidence
        actor, _ = resolve_inventory_access(request.user)
        rows = visible_lot_evidence(actor, InventoryLotEvidence.objects.all())
        for key in ('warehouse_id','internal_sku_id','source_key'):
            if params.get(key):
                value = params[key]
                if key != 'source_key':
                    try:
                        value = int(value)
                        if value <= 0: raise ValueError()
                    except (ValueError,TypeError):
                        raise ValidationError({key:'须为正整数。'})
                rows = rows.filter(**{key:value})
        detailed = str(params.get('include_lots','false')).lower() == 'true'
        if detailed and not all(params.get(k) for k in ('source_key','warehouse_id','internal_sku_id')):
            raise ValidationError('查看完整批次内容时须指定来源编号、仓库和SKU。')
        count = rows.count()
        result = []
        for obj in rows[offset:offset+limit]:
            row = {key:getattr(obj,key) for key in ('id','warehouse_id','internal_sku_id','source_key','as_of_date','evidence_reference','evidence_hash','source_type','created_at')}
            row['lot_count'] = len(obj.lots)
            if detailed: row['lots'] = obj.lots
            result.append(row)
        return success_response({'results':result,'count':count,'limit':limit,'offset':offset})
    def post(self, request):
        data = request.data
        try:
            def resolve(model, id_key, code_key, field):
                supplied = data.get(id_key)
                code = str(data.get(code_key) or '').strip()
                rows = model.objects.filter(tenant_id=request.user.tenant_id)
                if supplied not in (None,''):
                    if isinstance(supplied,bool) or not str(supplied).isdigit() or int(supplied) <= 0: raise ValueError()
                    rows = rows.filter(pk=int(supplied))
                elif not code:
                    raise ValueError()
                if code:
                    rows = rows.filter(**{field+'__iexact':code})
                ids = list(rows.values_list('pk',flat=True)[:2])
                if len(ids) != 1:
                    raise ValidationError({code_key:'编码不存在、不唯一或与编号不一致。'})
                return ids[0]
            warehouse = resolve(WarehouseMaster,'warehouse_id','warehouse_code','code')
            sku = resolve(ProductSKU,'internal_sku_id','sku_code','sku_code')
            item = WarehouseMaster.objects.filter(pk=warehouse,tenant_id=request.user.tenant_id).first()
            if item is None or not ProductSKU.objects.filter(pk=sku,tenant_id=request.user.tenant_id).exists():
                raise ValidationError('仓库与商品必须属于当前租户。')
            zone_name = COUNTRY_ZONES.get((item.country_code or '').upper())
            if not zone_name:
                zone_name = CountrySiteMaster.objects.filter(tenant_id=request.user.tenant_id,country_code__iexact=item.country_code).values_list('timezone',flat=True).first()
            try:
                business_today = timezone.now().astimezone(ZoneInfo(zone_name)).date()
            except (TypeError,ZoneInfoNotFoundError):
                raise ValidationError('仓库国家时区未配置，无法验证证据业务日期。')
            asof = date.fromisoformat(data['as_of_date'])
            lots = data['lots']
            key, reference = data['source_key'].strip(), data['evidence_reference'].strip()
            source = data['source_type']
            if warehouse <= 0 or sku <= 0 or asof.year < 1900 or asof.year > 9998 or source not in ('warehouse_balance_report','verified_manual_evidence') or not key or len(key)>160 or not reference or len(reference)>500 or asof>business_today or not isinstance(lots,list) or not 1<=len(lots)<=2000: raise ValueError()
            codes=set(); normalized=[]
            for lot in lots:
                code=lot['lot_code'].strip(); received=date.fromisoformat(lot['received_date']); qty=Decimal(str(lot['remaining_qty']))
                if not code or len(code)>160 or code in codes or received.year<1900 or received>asof or not qty.is_finite() or qty<0 or qty>Decimal('99999999999999.9999') or qty.as_tuple().exponent < -4: raise ValueError()
                codes.add(code); normalized.append(dict(lot_code=code,received_date=str(received),remaining_qty=str(qty.normalize())))
        except (KeyError, TypeError, ValueError, InvalidOperation, AttributeError):
            raise ValidationError('完整批次集、日期、非负数量、证据引用和来源必填且须合法。')
        from .inventory_dashboard_access import visible_inventory_snapshots
        if not visible_inventory_snapshots(request.user, write_permission="inventory.lot.manage").filter(warehouse_id=warehouse,warehouse__tenant_id=request.user.tenant_id,internal_sku_id=sku,internal_sku__tenant_id=request.user.tenant_id).exists():
            raise ValidationError('仓库与SKU不属于当前租户库存。')
        payload=dict(warehouse_id=warehouse,internal_sku_id=sku,as_of_date=str(asof),lots=sorted(normalized,key=lambda x:x['lot_code']),evidence_reference=reference,source_type=source)
        digest=hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        with transaction.atomic():
            obj,created=InventoryLotEvidence.objects.get_or_create(tenant=request.user.tenant,warehouse_id=warehouse,internal_sku_id=sku,source_key=key,defaults=dict(**payload,evidence_hash=digest,created_by=request.user))
            if obj.evidence_hash!=digest: raise ValidationError('source_key已用于不同内容。')
        return success_response(dict(id=obj.pk,created=created,evidence_hash=digest))
