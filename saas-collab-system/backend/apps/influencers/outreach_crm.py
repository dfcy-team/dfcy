"""Feishu-compatible planning records; never dispatch or feed the delivery ledger."""
import re

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework import serializers

from apps.common.responses import success_response
from apps.masterdata.models import StoreMaster
from .models import OutreachCRMRow
from .outreach_sends import sent_success
from .scopes import filter_queryset, require_scope
from .views import DeclaredApplicationPermission, ScopedInfluencerView

FIELDS = (
    "建联次数 店铺名 建联话术 商品ID 建联话术2 商品ID2 图片地址 商品类目 粉丝数 GMV 成交件数 "
    "平均每个视频的播放量 预计发布率 平均佣金率（小于多少） 内容类型 过去90天未邀约的达人 "
    "粉丝性别 平均每场直播的观看人数 互动率 品牌合作 是否过滤X天内的消息 是否运行完成 "
    "发送成功次数 排除前多少名达人 创建时间 下发人 父记录 任务名称"
).split()
INVITE_FIELDS = (
    "建联次数 店铺名 商品ID 佣金百分百 广告佣金百分百 邀约内容 邀约有效期 任务名 商品类目 粉丝数 GMV 成交件数 "
    "平均每个视频的播放量 预计发布率 平均佣金率（小于多少） 内容类型 过去90天未邀约的达人 "
    "粉丝性别 平均每场直播的观看人数 互动率 品牌合作 是否过滤X天内的消息 是否运行完成 "
    "发送成功次数 创建时间 父记录 下发人"
).split()
SYSTEM = {"店铺名", "是否运行完成", "发送成功次数", "创建时间", "下发人", "父记录"}
MULTI = {"商品类目", "GMV", "成交件数"}
NUMBERS = {"建联次数", "粉丝数", "平均每个视频的播放量", "平均每场直播的观看人数", "排除前多少名达人"}
OPTIONS = {
    "商品类目": ("家居用品 厨房用品 家纺布艺 家电 女装与女士内衣 穆斯林时尚 鞋靴 美妆个护 手机与数码 "
             "电脑办公 宠物用品 母婴用品 运动与户外 玩具和爱好 家具 五金工具 家装建材 汽车与摩托车 "
             "时尚配件 食品饮料 保健 图书、杂志和音频 儿童时尚 男装与男士内衣 箱包 虚拟商品 收藏品 "
             "珠宝与衍生品 票务与代金券 家居用品>家居收纳 家居用品>浴室用品").split(),
    "GMV": ["10K+", "1K-10K", "100-1K", "0-100"],
    "成交件数": ["0-10", "10-100", "100-1000", "1000+"],
    "预计发布率": ["合格", "良好", "优秀"],
    "平均佣金率（小于多少）": ["全部", "20%", "15%", "10%", "5%"],
    "内容类型": ["全部", "视频数据", "直播数据"],
    "过去90天未邀约的达人": ["是", "否"],
    "是否过滤X天内的消息": ["7", "15", "30", "60"],
}
CHANNEL = serializers.ChoiceField(choices=["im", "invite"], default="im")
RATES = {"佣金百分百", "广告佣金百分百"}
INVITE_OPTIONS = {**OPTIONS, "GMV": OPTIONS["GMV"] + ["500", "5000"],
                  "成交件数": OPTIONS["成交件数"] + ["200", "10K+"]}


def columns(channel):
    options = INVITE_OPTIONS if channel == "invite" else OPTIONS
    labels = {"佣金百分百":"佣金 (%)", "广告佣金百分百":"广告佣金 (%)", "邀约有效期":"有效期 (天)"}
    return [dict(name=k, label=labels.get(k, k), readonly=k in SYSTEM, multi=k in MULTI,
                 numeric=k in NUMBERS or k in RATES or k == "邀约有效期", options=options.get(k, []))
            for k in (INVITE_FIELDS if channel == "invite" else FIELDS)]


class PlanInput(serializers.Serializer):
    channel = CHANNEL
    id = serializers.IntegerField(min_value=1, required=False)
    version = serializers.IntegerField(min_value=1, required=False)
    store = serializers.IntegerField(min_value=1)
    fields = serializers.DictField()

    def validate_fields(self, fields):
        invite = self.initial_data.get("channel") == "invite"
        options = INVITE_OPTIONS if invite else OPTIONS
        if set(fields) - (set(INVITE_FIELDS if invite else FIELDS) - SYSTEM):
            raise ValidationError("不能修改系统字段或发送结果")
        clean = {}
        for name, value in fields.items():
            if name in MULTI:
                if not isinstance(value, list) or not all(v in options[name] for v in value):
                    raise ValidationError(f"{name}选项不正确")
                clean[name] = list(dict.fromkeys(value))
                continue
            if not isinstance(value, str) or len(value) > (2000 if name.startswith("建联话术") or name == "邀约内容" else 1000):
                raise ValidationError(f"{name}内容无效或超长")
            value = value.strip()
            if value and name in RATES and (not re.fullmatch(r"[0-9]{1,3}(?:\.[0-9]{1,2})?", value) or float(value) > 100):
                raise ValidationError("佣金请填写 0 到 100 之间的百分数，最多两位小数")
            if value and name in options and value not in options[name]:
                raise ValidationError(f"{name}选项不正确")
            if value and name in NUMBERS and not re.fullmatch(r"[0-9]{1,9}", value):
                raise ValidationError(f"{name}请填写非负整数")
            if value and name in ("商品ID", "商品ID2") and not re.fullmatch(r"[0-9]{1,25}", value):
                raise ValidationError("商品 ID 必须为完整数字，不能使用科学计数法")
            clean[name] = value
        if invite and (not clean.get("佣金百分百") or not re.fullmatch(r"[1-9][0-9]{0,3}", clean.get("邀约有效期", ""))):
            raise ValidationError("请填写定向佣金和有效天数")
        if not clean.get("商品ID") or not clean.get("邀约内容" if invite else "建联话术") or not int(clean.get("建联次数") or 0):
            raise ValidationError("请填写商品 ID、话术和正整数建联次数")
        if bool(clean.get("商品ID2")) != bool(clean.get("建联话术2")):
            raise ValidationError("第二组商品和话术需同时填写")
        return clean


def represent(row):
    fields = dict(row.fields, 店铺名=row.store.name, 创建时间=int(row.created_at.timestamp() * 1000))
    quantity = fields.get("建联次数") or ""
    return dict(id=row.pk, channel=row.channel, version=row.version, store=row.store_id, source=row.source_id, fields=fields,
                planned=int(quantity) if re.fullmatch(r"[0-9]{1,9}", quantity) else None,
                success=sent_success(fields))


class OutreachCRMView(ScopedInfluencerView):
    permission_classes = [DeclaredApplicationPermission]
    read_permission_code = "influencers.outreach.view"
    write_permission_code = "influencers.outreach.manage"

    def stores(self, user, code):
        require_scope(user, code)
        return filter_queryset(user, StoreMaster.objects.filter(platform__platform_type="tiktok"), code)

    def get(self, request):
        user = request.user
        stores = self.stores(user, self.read_permission_code)
        channel = CHANNEL.run_validation(request.query_params.get("channel", "im"))
        rows = OutreachCRMRow.objects.filter(tenant=user.tenant, store__in=stores, channel=channel).select_related("store")
        if "store" in request.query_params or "product" in request.query_params:
            shop = serializers.IntegerField(min_value=1).run_validation(request.query_params.get("store"))
            product = serializers.RegexField(r"^[0-9]{1,25}$").run_validation(request.query_params.get("product"))
            rows = rows.filter(store_id=shop, fields__商品ID=product)
        page = serializers.IntegerField(min_value=1, max_value=100000).run_validation(request.query_params.get("page", 1))
        offset = (page - 1) * 200
        batch = list(rows.order_by("-created_at", "-pk")[offset:offset + 201])
        return success_response(dict(columns=columns(channel), stores=list(stores.values("id", "name", "status")),
                                     items=[represent(row) for row in batch[:200]], more=len(batch) > 200))

    @transaction.atomic
    def post(self, request):
        form = PlanInput(data=request.data)
        form.is_valid(raise_exception=True)
        data = form.validated_data
        user = request.user
        stores = self.stores(user, self.write_permission_code).filter(status="active")
        store = get_object_or_404(stores, pk=data["store"])
        if "id" in data:
            row = get_object_or_404(OutreachCRMRow.objects.select_for_update(), tenant=user.tenant,
                                    store__in=stores, pk=data["id"], channel=data["channel"])
            if row.source_id:
                raise ValidationError("飞书原始记录只读，请复制为新计划")
            if row.version != data.get("version"):
                raise ValidationError("记录已更新，请刷新后重试")
            row.version += 1
        else:
            row = OutreachCRMRow(tenant=user.tenant, channel=data["channel"])
        row.store = store
        row.editor = user
        row.fields = dict(data["fields"], 下发人=row.fields.get("下发人") or user.full_name or user.username)
        row.save()
        return success_response(represent(row))
