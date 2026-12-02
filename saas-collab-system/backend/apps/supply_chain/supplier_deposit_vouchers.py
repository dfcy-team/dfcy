"""Append-only evidence; deliberately never invokes financial registration."""
from io import BytesIO
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from .api import key
from .models import PaymentVoucher, SupplierDepositEntry, domain_write
from .permissions import MANAGE, VIEW
from .supplier_deposits import suppliers_for
from .views import InternalAPI
from . import services
from .payment_vouchers import _validate_file, _metadata, _store_content, _read_content, MAX_PER_REVISION


def entry_for(actor, entry_id, permission):
    entry = SupplierDepositEntry.objects.filter(pk=entry_id, tenant_id=actor.tenant_id,
        supplier__in=suppliers_for(actor, permission)).first()
    if entry is None:
        raise NotFound('定金流水不存在或无权访问。')
    return entry


def evidence(actor, entry):
    parents = [entry.pk]
    if entry.kind == 'transfer' and entry.deposit_id:
        parents.append(entry.deposit_id)
    condition = Q(supplier_deposit_id__in=parents, supplier_deposit__supplier_id=entry.supplier_id,
        supplier_deposit__tenant_id=actor.tenant_id)
    if entry.payment_id:
        condition |= Q(payment_id=entry.payment_id, payment__tenant_id=actor.tenant_id,
            payment__purchase_order__supplier_id=entry.supplier_id)
    return PaymentVoucher.objects.filter(condition, tenant_id=actor.tenant_id).select_related('created_by').defer('content')


def metadata(voucher, entry_id):
    return {**_metadata(voucher), 'inherited': voucher.supplier_deposit_id != entry_id,
        'download_url': f'/api/internal/supply-chain/v2/supplier-deposits/{entry_id}/vouchers/{voucher.pk}/download/'}


class SupplierDepositVouchers(InternalAPI):
    http_method_names = ['get', 'post', 'options']

    def get(self, request, entry_id):
        entry = entry_for(request.user, entry_id, VIEW)
        return Response({'data': [metadata(v, entry.pk) for v in evidence(request.user, entry)]})

    def post(self, request, entry_id):
        actor = request.user
        entry = entry_for(actor, entry_id, MANAGE)
        if set(request.data.keys()) - {'file'}:
            raise ValidationError('补录仅接受凭证文件。')
        name, media_type, body, digest = _validate_file(request.FILES.get('file'))
        if not media_type.startswith('image/'):
            raise ValidationError('定金凭证仅支持JPG、PNG图片。')
        idem = key(request)
        with transaction.atomic():
            services._tenant_lock(actor)
            prior = PaymentVoucher.objects.filter(tenant_id=actor.tenant_id,
                supplier_deposit=entry, idempotency_key=idem).select_related('created_by').first()
            if prior:
                if prior.sha256 != digest or prior.file_name != name:
                    raise ValidationError('上传标识已用于另一张凭证。')
                return Response({'data': metadata(prior, entry.pk)})
            if PaymentVoucher.objects.filter(tenant_id=actor.tenant_id, supplier_deposit=entry).count() >= MAX_PER_REVISION:
                raise ValidationError('每笔定金流水最多上传20张凭证。')
            fields = _store_content(body=body, tenant_id=actor.tenant_id, parent_kind='supplier_deposit',
                parent_id=entry.pk, idempotency_key=idem, sha256=digest)
            with domain_write():
                voucher = PaymentVoucher.objects.create(tenant_id=actor.tenant_id, created_by=actor,
                    supplier_deposit=entry, file_name=name, media_type=media_type, byte_size=len(body),
                    sha256=digest, idempotency_key=idem, **fields)
                services._event(actor, entry, 'supplier_deposit_voucher_uploaded', idem,
                    {'file_name': name, 'sha256': digest}, audit={'payment_voucher_id': voucher.pk})
        return Response({'data': metadata(voucher, entry.pk)}, status=201)


class SupplierDepositVoucherDownload(InternalAPI):
    http_method_names = ['get', 'options']

    def get(self, request, entry_id, voucher_id):
        entry = entry_for(request.user, entry_id, VIEW)
        voucher = evidence(request.user, entry).filter(pk=voucher_id).first()
        if voucher is None:
            raise NotFound('凭证不存在或无权访问。')
        response = FileResponse(BytesIO(_read_content(voucher)), as_attachment=True,
            filename=voucher.file_name, content_type=voucher.media_type)
        response['Cache-Control'] = 'private, no-store'
        response['X-Content-Type-Options'] = 'nosniff'
        response['X-File-SHA256'] = voucher.sha256
        return response
