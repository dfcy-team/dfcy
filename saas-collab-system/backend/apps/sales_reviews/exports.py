"""Export only already scoped, filtered review querysets."""
from io import BytesIO

from django.http import HttpResponse
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

from .models import ReviewEvent
from .worktime import BJ


def export_xlsx(view, rows, user, stores):
    title = {"list": "评论列表", "stats": "商品评价", "issues": "差评处理"}[view]
    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title)
    sheet.freeze_panes = "A2"
    count = 0

    def safe(value):
        if not isinstance(value, str):
            return value
        cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value))
        cell.data_type = "s"
        return cell

    if view == "stats":
        sheet.append(["内部编码", "商品名称", "平台商品", "店铺与规格", "评价数", "评分", "差评数",
                      "累计加权评分", "近7天", "前7天", "近30天"])
        for product in rows:
            variants = "、".join(f"{v['shop']}/{v['product']}/{v['sku']}" for v in product["variants"])
            sheet.append([safe(x) for x in [product["code"], product["title"], product["product_key"], variants,
                product["total"], product["avg"], product["low"], product["all_avg"], product["week_avg"],
                product["prior_avg"], product["month_avg"]]])
            count += 1
    else:
        header = ["评价ID", "店铺", "平台商品", "SKU", "星级", "原评", "发表时间（北京）", "首次同步（北京）"]
        if view == "issues":
            header += ["状态", "截止时间（北京）", "跟进记录数"]
        sheet.append(header)
        for row in rows.iterator(chunk_size=500):
            values = [str(row.pk), row.store.code, row.product, row.sku, row.stars, row.text,
                      row.posted.astimezone(BJ).replace(tzinfo=None),
                      row.first_seen_at.astimezone(BJ).replace(tzinfo=None) if row.first_seen_at else None]
            if view == "issues":
                values += [row.stage, row.deadline.astimezone(BJ).replace(tzinfo=None), row.notes]
            sheet.append([safe(x) for x in values])
            count += 1
    output = BytesIO()
    workbook.save(output)
    ReviewEvent.objects.bulk_create([ReviewEvent(store_id=pk, actor=user, kind="export", action=title,
        status="success", data={"view":view}) for pk in stores])
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="reviews-{view}.xlsx"'
    response["Cache-Control"] = "private, no-store"
    response["X-Export-Rows"] = str(count)
    return response
