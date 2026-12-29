import csv
import io
import json
from zipfile import BadZipFile

from django.db.models import Count
from django.http import StreamingHttpResponse
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.views import APIView

from apps.common.responses import success_response
from apps.permissions.api_permissions import DeclaredApplicationPermission
from .warehouse_bill_uploads import describe, owned_job, request_operation, require_original, upload_bill, source_path
from .warehouse_bill_parser import BillError
from .warehouse_fee_models import WarehouseBillUpload
from .warehouse_fee_services import PREFIX
from .warehouse_bill_edits import audit_id, match_status, order_lookup
from .models import FinanceAuditLog


class WarehouseBillView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = PREFIX + 'import'
    write_permission_code = PREFIX + 'import'
    operation = ''

    def get(self, request, pk=None):
        require_original(request.user)
        if pk is None and request.query_params.get('plans') == '1':
            from .warehouse_bill_plans import history
            return success_response(history(request.user))
        if pk is None:
            jobs = WarehouseBillUpload.objects.filter(tenant=request.user.tenant, uploaded_by=request.user).order_by('-created_at')[:50]
            return success_response({'results': [describe(owned_job(request.user, j.pk)) for j in jobs]})
        job = owned_job(request.user, pk)
        if 'revision' in request.query_params:
            from .warehouse_bill_revisions import comparison_page
            field = serializers.IntegerField(min_value=1)
            return success_response(comparison_page(job, field.run_validation(request.query_params['revision']),
                                                    field.run_validation(request.query_params.get('page', 1))))
        if self.operation == 'format-preview':
            from .warehouse_bill_formats import resolution_samples
            from .warehouse_bill_rule_resolution import editable_config
            try:
                data = format_sample(request.user, source_path(job))
                snapshot = job.overrides.get('format_config') or job.summary.get('applied_rule', {}).get('config')
                if snapshot:
                    try:
                        data['resolved_snapshot'] = editable_config(snapshot, resolution_samples(source_path(job), snapshot))
                    except BillError:
                        pass
                return success_response(data)
            except BillError as exc:
                raise ValidationError(str(exc)) from exc
        if request.query_params.get('issues_page') is not None:
            page = serializers.IntegerField(min_value=1).run_validation(request.query_params['issues_page'])
            findings = job.summary.get('validation', {}).get('items', [])
            return success_response({'count':len(findings),'results':findings[(page-1)*100:page*100]})
        if request.query_params.get('audit_row') is not None:
            number = serializers.IntegerField(min_value=1).run_validation(request.query_params['audit_row'])
            row = job.rows.filter(number=number).first()
            if not row:
                raise ValidationError('当前账单不存在该记录。')
            events = FinanceAuditLog.objects.filter(tenant=request.user.tenant, object_type='warehouse_bill_row',
                object_id=audit_id(job, row)).order_by('-id')[:50]
            return success_response({'results': [{'id': event.pk, 'action': event.action, 'actor': event.actor_id,
                'at': event.created_at, 'detail': event.masked_detail} for event in events]})
        if self.operation == 'errors':
            from .warehouse_bill_uploads import require_bill_action
            require_bill_action(request.user, 'export')
            def content():
                yield '\ufeff'
                stream = io.StringIO()
                writer = csv.writer(stream)
                def line(values):
                    stream.seek(0); stream.truncate()
                    writer.writerow(["'" + str(v) if str(v).lstrip().startswith(('=', '+', '-', '@')) else v for v in values])
                    return stream.getvalue()
                yield line(['工作表', '原行号', '原店铺', '原仓库', '平台订单号', '金额', '币种', '待核对原因'])
                for finding in job.summary.get('validation',{}).get('items',[]):
                    yield line([finding.get('sheet',''),finding.get('row',''),'','','','','CNY',
                                finding['code'] + ' / ' + finding['level'] + ' / ' + finding['message']])
                for row in job.rows.filter(status='error').order_by('number').iterator(chunk_size=1000):
                    yield line([row.source.get('sheet'), row.source.get('row'), row.source.get('raw_store'), row.source.get('raw_warehouse'),
                                row.data.get('external_order_id'), row.data.get('amount'), row.data.get('currency'), row.error])
            response = StreamingHttpResponse(content(), content_type='text/csv; charset=utf-8')
            response['Content-Disposition'] = 'attachment; filename="warehouse_bill_errors.csv"'
            return response
        page = serializers.IntegerField(min_value=1).run_validation(request.query_params.get('page', 1))
        size = serializers.IntegerField(min_value=1, max_value=100).run_validation(request.query_params.get('page_size', 20))
        rows = job.rows.all()
        status = request.query_params.get('status')
        if status:
            status = serializers.ChoiceField(choices=['valid', 'error', 'created', 'existing']).run_validation(status)
            rows = rows.filter(status=status)
        kind = request.query_params.get('kind')
        if kind:
            rows = rows.filter(data__kind=serializers.ChoiceField(choices=['order', 'other']).run_validation(kind))
        counts = dict(job.rows.values('status').annotate(total=Count('pk')).values_list('status', 'total'))
        page_rows = list(rows.order_by('number')[(page - 1) * size:page * size])
        orders = order_lookup(request.user, page_rows)
        from .warehouse_bill_revisions import version_info
        versions = job.revisions.filter(state__in=['review', 'adopted', 'rejected']).order_by('-version')
        return success_response({**describe(job), 'revisions': [version_info(v) for v in versions.defer('baseline', 'summary', 'options')], 'counts': counts, 'count': rows.count(), 'results': [
            {'number': r.number, 'data': r.data, 'source': r.source, 'error': r.error, 'status': r.status,
             'fee_id': r.fee_id, 'match_status': r.source.get('matching', {}).get('status') or match_status(r.data, orders)} for r in page_rows]})

    def post(self, request, pk=None):
        try:
            return self.post_checked(request, pk)
        except BillError as exc:
            raise ValidationError(str(exc)) from exc

    def post_checked(self, request, pk=None):
        if self.operation == 'format-preview':
            from .warehouse_bill_formats import inspect_file
            job = owned_job(request.user, pk)
            if set(request.data) != {'spec'}: raise ValidationError('请提供工作表范围。')
            return success_response(inspect_file(source_path(job),request.data['spec']))
        require_original(request.user)
        if pk is None and request.data.get('operation') in ('plan_preview', 'plan_start', 'plan_resume'):
            from .warehouse_bill_plans import preview, submit
            service = preview if request.data['operation'] == 'plan_preview' else submit
            return success_response(service(request.user, request.data))
        if pk is None:
            try:
                supplied = json.loads(request.data.get('options', '{}'))
            except (ValueError, TypeError) as exc:
                raise ValidationError('解析选项不是有效JSON。') from exc
            job = upload_bill(request.user, request.FILES.get('file'), supplied,
                defer_parse=request.data.get('defer_parse') == 'true')
        else:
            job = request_operation(request.user, pk, request.data)
        job.refresh_from_db()
        return success_response(describe(job), status=200 if request.data.get('operation') in {'edit', 'restore', 'settle','register', 'save_drafts', 'allocate_difference', 'review_difference', 'bind_refund', 'assign', 'adopt_revision', 'reject_revision'} else 202)


def format_sample(user, source):
    from .warehouse_bill_formats import inspect_file, rules_for, resolution_samples
    from .warehouse_bill_rule_resolution import editable_config
    data = inspect_file(source)
    resolutions = data['rule_resolutions'] = {}
    for rule in rules_for(user):
        try:
            config = editable_config(rule.config, resolution_samples(source, rule.config))
            resolutions[str(rule.pk)] = {'version': rule.version, 'config': config}
        except BillError as exc:
            resolutions[str(rule.pk)] = {'version': rule.version, 'error': str(exc)}
    return data


def preview_sample(request):
    from .warehouse_bill_uploads import MAX_UPLOAD, ParseOptions
    from .warehouse_bill_formats import inspect_file, parse_new_bill
    require_original(request.user)
    file = request.FILES['file']
    if not file.name.lower().endswith('.xlsx') or file.size > MAX_UPLOAD:
        raise ValidationError('请选择不超过128MB的xlsx账单。')
    try:
        payload = json.loads(request.data.get('sample', '{}'))
    except (ValueError, TypeError):
        raise ValidationError('样本配置无效。')
    if payload == {}:
        return format_sample(request.user, file)
    if isinstance(payload, dict) and set(payload) == {'spec'} and isinstance(payload['spec'], dict):
        return inspect_file(file, payload['spec'])
    if not isinstance(payload, dict) or not payload.get('format_config'):
        raise ValidationError('试解析需要当前格式配置。')
    serializer = ParseOptions(data=payload)
    serializer.is_valid(raise_exception=True)
    facts, summary = parse_new_bill(request.user, file, file.name,
        {**serializer.validated_data, 'order_warehouse':True})
    return {'count':len(facts), 'shipment_counts':summary.get('shipment_counts', {}), 'total':summary['file_total'], 'difference':summary['net_difference'],
            'blocking':summary['validation']['blocking'], 'issues':summary['validation']['count'],
            'messages':list(dict.fromkeys(i['message'] for i in summary['validation']['items'][:10]))}


class WarehouseFormatRuleView(APIView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = PREFIX + 'import'
    write_permission_code = PREFIX + 'import'

    def get(self, request):
        from .warehouse_bill_formats import rules_for, describe_rule, successful_rule_files
        rules = list(rules_for(request.user))
        files = successful_rule_files(request.user, rules)
        from .warehouse_actual import temu_policy
        from .warehouse_fee_services import scope_configs
        policy = temu_policy(request.user) if scope_configs(request.user, 'import') is None else None
        return success_response({'results':[describe_rule(r, files[str(r.pk)]) for r in rules], 'temu_rule':policy})

    def post(self, request):
        from .warehouse_bill_formats import save_rule, describe_rule, archive_rule
        try:
            if 'file' in request.FILES:
                return success_response(preview_sample(request))
            if request.data.get('operation') == 'temu_rule':
                from .warehouse_actual import update_temu_policy
                return success_response(update_temu_policy(request.user,request.data))
            if request.data.get('operation') == 'archive':
                archive_rule(request.user, request.data)
                return success_response({'archived':True})
            return success_response(describe_rule(save_rule(request.user, request.data)),status=201)
        except BadZipFile as exc:
            raise ValidationError('无法读取样本，请检查 Excel 文件是否损坏。') from exc
        except BillError as exc:
            raise ValidationError(str(exc)) from exc


def bill_endpoint(operation='', *, methods=None):
    return type('WarehouseBillEndpoint', (WarehouseBillView,), {'__module__': __name__, 'operation': operation,
        'http_method_names': methods or ['get', 'post', 'head', 'options']}).as_view()
