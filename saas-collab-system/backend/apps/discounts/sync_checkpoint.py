"""Bounded read-only discount sync checkpoints, scoped to one existing attempt."""
import json
import hashlib
from datetime import timedelta

from django.db import connections
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .domain import digest
from .provider import MAX_ITEMS, MAX_PAGES, TK_BASE, CatalogueShapeMismatch, PlatformFailure, normalized_activity


class SyncSliceExpired(PlatformFailure):
    pass


class SyncCheckpoint:
    def __init__(self, attempt):
        self.attempt = attempt
        self._saved_signature = None
        self.state = attempt.target.setdefault("checkpoint", {"created_at": timezone.now().isoformat(), "page": 1, "index": 0, "seen": []})
        if timezone.now() - timezone.datetime.fromisoformat(self.state["created_at"]) > timedelta(hours=24):
            raise PlatformFailure("同步检查点已超过24小时，请重新发起完整同步。")

    def track_quick(self, adapter):
        metrics = getattr(adapter, "metrics", None)
        self.metrics = metrics if isinstance(metrics, dict) else {}
        self.previous_wait = self.attempt.target.get("wait_ms", 0)

    def save(self):
        # One list page and one activity only; never keep a whole shop in memory.
        detail = self.state.get("detail") or {}
        if len(detail.get("items", [])) > MAX_ITEMS or len(self.state["seen"]) > 10000:
            raise ValidationError("同步检查点超过安全上限。")
        serialized = json.dumps(self.state, ensure_ascii=False)
        checksum = hashlib.sha256()
        size = 0
        for start in range(0, len(serialized), 65536):
            chunk = serialized[start:start + 65536].encode()
            size += len(chunk)
            if size > 8 * 1024 * 1024:
                raise ValidationError("同步检查点超过8MiB安全上限。")
            checksum.update(chunk)
        del serialized
        target = self.attempt.target
        quick = target.get("op") == "quick_check"
        if quick:
            target["wait_ms"] = getattr(self, "previous_wait", 0) + getattr(self, "metrics", {}).get("pace_ms", 0)
        signature = (checksum.digest(), digest({k: v for k, v in self.attempt.target.items() if k != "checkpoint"}))
        alias = getattr(getattr(self.attempt, "_state", None), "db", None) or "default"
        in_transaction = connections[alias].in_atomic_block
        if not in_transaction and signature == self._saved_signature:
            return
        message = f"第{self.state['page']}页，已保存{target.get('activities', 0)}个活动、{target.get('items', 0)}个SKU"
        if detail.get("items"):
            message += f"，当前活动{len(detail['items'])}个SKU，已核对{detail.get('checked', 0)}个商品链接"
        done = self.state.get("index", 0)
        total = self.state.get("total")
        if total is not None:
            done = len(self.state["seen"])
        elif "rows" in self.state and not self.state.get("more"):
            total = len(self.state["rows"])
            if "pending" not in self.state and "more" in self.state:
                total += len(self.state["seen"]) - done
                done = len(self.state["seen"])
        if total and 0 < done < total:
            elapsed = (timezone.now() - timezone.datetime.fromisoformat(self.state["created_at"])).total_seconds()
            if elapsed >= 5:
                message += f"，余{total-done}项，均速{done*60/elapsed:.1f}项/分，预计还需{max(1,round((total-done)*elapsed/done))}秒"
        if quick:
            selected = target.get("selected") or {}
            if selected:
                done = self.state["index"] if "rows" in self.state else len(self.state["seen"])
                message = f"已核对活动 {done}/{len(selected)}"
                if "tk_catalogue" in self.state:
                    message += f" · 商品目录 {self.state['tk_catalogue']['pages']} 页"
                if detail:
                    message += f" · 当前活动 {len(detail.get('items', []))} 条规格"
            else:
                message = f"已读取商品 {len(self.state['seen'])}"
            if "rows" not in self.state:
                message += f" · 已读取 {self.state.get('sku_count', 0)} 条规格"
            message += f" · 限速等待 {target['wait_ms'] / 1000:.1f} 秒 · 续跑 {target.get('sync_slices', 0)} 次"
        type(self.attempt).objects.filter(pk=self.attempt.pk).update(target=target, message=message)
        self._saved_signature = None if in_transaction else signature

    def activities(self, adapter):
        if adapter.platform == "tiktok":
            yield from self.tiktok(adapter)
            return
        if adapter.platform == "lazada":
            yield from self.lazada(adapter)
            return
        state = self.state
        while state["page"] <= MAX_PAGES:
            if "rows" not in state:
                data = adapter.call("/api/v2/discount/get_discount_list", query={"discount_status": "all", "page_no": state["page"], "page_size": 100})
                rows, more = data.get("discount_list"), data.get("more")
                if not isinstance(rows, list) or len(rows) > 100 or type(more) is not bool or (more and not rows):
                    raise ValidationError("平台列表分页不完整。")
                entries = [normalized_activity(row, "shopee") for row in rows]
                entries.sort(key=lambda row: row["status"] == "expired")
                state.update(rows=entries, more=more)
                self.save()
            while state["index"] < len(state["rows"]):
                metadata = state["rows"][state["index"]]
                key = metadata["external_id"]
                if not key or key == "None" or key in state["seen"]:
                    raise ValidationError("平台返回重复或无效活动；同步不完整。")
                state.setdefault("detail", {"external_id": key, "page": 1, "items": [], "complete": False})
                adapter.detail_checkpoint = state["detail"]
                yield adapter.detail(key)
                # Advance only after the caller has committed a complete activity.
                state["seen"].append(key)
                state["index"] += 1
                state.pop("detail", None)
                adapter.detail_checkpoint = None
                self.save()
            if not state["more"]:
                return
            state["page"] += 1
            state["index"] = 0
            state.pop("rows")
            self.save()
        raise ValidationError("分页超过安全上限；未标记为同步完成。")

    def tiktok(self, adapter):
        s = self.state
        while "rows" not in s:
            if s["page"] > MAX_PAGES:
                raise ValidationError("活动目录超出分页上限。")
            cursor = s.get("cursor")
            data = adapter.call(TK_BASE + "/search", "POST", body={"page_size": 100, **({"page_token": cursor} if cursor else {})})
            rows = data.get("activities")
            token = str(data.get("next_page_token") or "")
            if not isinstance(rows, list) or len(rows) > 100 or (token and (not rows or token == cursor)):
                raise ValidationError("活动目录分页不完整。")
            seen = set(s["seen"])
            for row in rows:
                meta = normalized_activity(row, "tiktok")
                key = meta["external_id"]
                if not key.isdigit() or key in seen or len(seen) >= MAX_ITEMS:
                    raise ValidationError("活动目录标识重复、无效或超出上限。")
                seen.add(key)
                s["seen"].append(key)
                if row.get("activity_type") in (None, "FIXED_PRICE", "DIRECT_DISCOUNT"):
                    s.setdefault("pending", []).append([meta["status"], key])
            if token:
                s.update(cursor=token, page=s["page"] + 1)
            else:
                if type(data.get("total_count")) is int and data["total_count"] != len(seen):
                    raise ValidationError("活动总数与分页不一致。")
                s.pop("cursor", None)
                s["rows"] = [key for status, key in sorted(s.pop("pending", []), key=lambda x: x[0] in {"expired", "deactivated"})]
            self.save()
        while s["index"] < len(s["rows"]):
            key = s["rows"][s["index"]]
            adapter.detail_checkpoint = s.setdefault("detail", {"external_id": key})
            try:
                meta, items = adapter.detail(key)
            except CatalogueShapeMismatch:
                meta = adapter.detail_checkpoint["meta"]
                if meta["status"] not in {"expired", "deactivated"}:
                    raise
                meta, items = {**meta, "items_available": False}, []
            if meta["kind"] in {"FIXED_PRICE", "DIRECT_DISCOUNT"}:
                yield meta, items
            s["index"] += 1
            s.pop("detail")
            adapter.detail_checkpoint = None
            self.save()

    def lazada(self, adapter):
        s = self.state
        while s["page"] <= MAX_PAGES:
            if "rows" not in s:
                offset = (s["page"] - 1) * 20
                data = adapter.call("/products/get", query={"filter": "all", "offset": offset, "limit": 20})
                rows = data.get("products")
                if not isinstance(rows, list) or len(rows) > 20:
                    raise ValidationError("商品分页不完整。")
                more = len(rows) == 20
                if "total_products" in data:
                    total = int(data["total_products"])
                    if total != s.setdefault("total", total) or total < offset + len(rows) or (not more and total != offset + len(rows)):
                        raise ValidationError("商品总数与分页不一致。")
                    more = total > offset + len(rows)
                s.update(rows=[adapter.lazada_detail(row) for row in rows], more=more)
                self.save()
            seen = set(s["seen"])
            while s["index"] < len(s["rows"]):
                meta, items = s["rows"][s["index"]]
                key = meta["external_id"]
                if not key or key == "None" or key in seen or len(seen) >= MAX_ITEMS:
                    raise ValidationError("商品标识无效、重复或超过上限。")
                if items:
                    yield meta, items
                seen.add(key)
                s["seen"].append(key)
                s["index"] += 1
            if not s["more"]:
                return
            s.pop("rows")
            s.update(index=0, page=s["page"] + 1)
            self.save()
        raise ValidationError("商品分页超过安全上限。")

    def catalogue(self, adapter, external_id, items, threshold=12):
        # Only for full sync. Reuse labels, never a stored price.
        from .models import Item
        from .provider import _tiktok_original_price

        tk = adapter.platform == "tiktok"
        links = {i["product_id"] for i in items}
        if not items or (tk and len(links) < threshold):
            return
        previous = Item.objects.filter(activity__store=adapter.store, activity__platform=adapter.platform,
            activity__external_id=external_id, activity__items_available=True,
            activity__synced_at__gte=timezone.now()-timedelta(hours=24))
        if not tk:
            previous = previous.filter(activity__status="expired")
        fields = ("spu", "seller_sku", "spec1", "spec2")
        labels = {(p, s): values for p, s, *values in previous.order_by().values_list(
            "product_id", "sku_id", *fields)[:MAX_ITEMS].iterator(chunk_size=200)}
        if not labels:
            return
        live = {}
        if tk:
            cursor = ""
            # Bound the catalogue lookup. Unresolved links use the normal detail path.
            for _ in range(2):
                page = adapter.call("/product/202309/products/search", "POST",
                    query={"page_size": 100, **({"page_token": cursor} if cursor else {})}, body={"status": "ALL"})
                products = page.get("products")
                if not isinstance(products, list) or len(products) > 100:
                    raise ValidationError("商品索引分页不完整。")
                for product in products:
                    pid = str(product.get("id") or "")
                    if pid not in links:
                        continue
                    for sku in product.get("skus") or []:
                        key = pid, str(sku.get("id") or "")
                        if key not in labels:
                            continue
                        if key in live:
                            raise ValidationError("商品索引规格重复。")
                        live[key] = (sku.get("seller_sku"), _tiktok_original_price(sku.get("price") or {}))
                token = page.get("next_page_token")
                if not token or token == cursor or links.issubset({key[0] for key in live}):
                    break
                cursor = token
        reused = 0
        for row in items:
            key = row["product_id"], row["sku_id"]
            values = labels.get(key)
            if not values or not values[1] or (key[1] != "0" and not values[2]):
                continue
            if any(row.get(f) and row[f] != v for f,v in zip(fields,values)):
                continue
            if tk:
                seller, price = live.get(key, (None, None))
                if seller != values[1] or price is None or key[1] == "0":
                    continue
                if row.get("original_price") is None:
                    row["original_price"] = price
            if row.get("original_price") is None:
                continue
            row.update(zip(fields, values))
            row["_catalogue_verified"] = True
            reused += 1
        target = self.attempt.target
        target["labels_reused"] = target.get("labels_reused", 0) + reused
