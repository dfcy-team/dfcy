from rest_framework import serializers


class ConfigRowSerializer(serializers.Serializer):
    store_id = serializers.IntegerField(min_value=1)
    activity_ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=200, default=list)
    spu = serializers.CharField(max_length=255, allow_blank=True)
    spec1 = serializers.CharField(max_length=255, allow_blank=True, default="")
    spec2 = serializers.CharField(max_length=255, allow_blank=True, default="")
    # Invalid specific prices must remain visible as blocked targets, not fall back to an SPU rule.
    price = serializers.CharField(max_length=40, allow_blank=True)
    time_mode = serializers.ChoiceField(choices=["keep", "set"], default="keep")
    start = serializers.CharField(max_length=40, allow_blank=True, default="")
    end = serializers.CharField(max_length=40, allow_blank=True, default="")


class ItemEditSerializer(serializers.Serializer):
    product_id = serializers.RegexField(r"^[0-9]{1,20}$")
    sku_id = serializers.RegexField(r"^[0-9]{1,20}$")
    op = serializers.ChoiceField(choices=["price", "add", "remove"], default="price")
    price = serializers.CharField(max_length=40, allow_blank=True, required=False)
    discount = serializers.CharField(max_length=40, allow_blank=True, allow_null=True, required=False)
    purchase_limit = serializers.IntegerField(min_value=-1, max_value=999999, allow_null=True, required=False)
    start = serializers.CharField(max_length=40, allow_blank=True, required=False)
    end = serializers.CharField(max_length=40, allow_blank=True, required=False)


class PreviewSerializer(serializers.Serializer):
    source = serializers.ChoiceField(choices=["quick", "manage"])
    configs = ConfigRowSerializer(many=True, max_length=200, required=False)
    store_id = serializers.IntegerField(min_value=1, required=False)
    activity_id = serializers.IntegerField(min_value=1, required=False)
    op = serializers.ChoiceField(choices=["edit", "create", "end", "delete"], required=False)
    after = serializers.DictField(required=False, default=dict)
    items = ItemEditSerializer(many=True, max_length=500, required=False)

    def validate(self, attrs):
        if attrs["source"] == "quick":
            if not attrs.get("configs"):
                raise serializers.ValidationError("请添加至少一行改价配置。")
        elif not attrs.get("store_id") or (attrs.get("op") != "create" and not attrs.get("activity_id")):
            raise serializers.ValidationError("请选择店铺和活动。")
        return attrs
