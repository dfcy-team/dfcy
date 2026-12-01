from django.http import HttpResponse
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.exceptions import PermissionDenied

from apps.common.module_gate import is_module_enabled

from .permissions import IsAdvertisingViewer
from .tiktok_ads_views import IsStoredMarketplaceBusinessViewer
from .tiktok_weekly_report import build_weekly_export, completed_sunday


class WeeklyQuery(serializers.Serializer):
    week_end = serializers.DateField(required=False, input_formats=['%Y-%m-%d'])
    store_id = serializers.IntegerField(required=False, min_value=1)

    def validate(self, attrs):
        if set(self.initial_data) - set(self.fields):
            raise serializers.ValidationError('不支持的周报参数。')
        return attrs


@api_view(['GET'])
@permission_classes([IsAdvertisingViewer, IsStoredMarketplaceBusinessViewer])
def export_tiktok_weekly_report(request):
    if not is_module_enabled('marketing'):
        raise PermissionDenied('营销管理模块当前已关闭。')
    query = WeeklyQuery(data=request.query_params)
    query.is_valid(raise_exception=True)
    week = query.validated_data.get('week_end') or completed_sunday()
    content = build_weekly_export(request.user, week, store_id=query.validated_data.get('store_id'))
    response = HttpResponse(content, content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="TikTok-weekly-{week.isoformat()}.xlsx"'
    response['Cache-Control'] = 'private, no-store'
    return response
