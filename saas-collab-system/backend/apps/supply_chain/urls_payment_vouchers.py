from django.urls import path

from .payment_vouchers import (PaymentVoucherDownload, PaymentVouchers,
    PaymentRecordVouchers, PaymentRecordVoucherDownload)

from .supplier_deposit_vouchers import SupplierDepositVouchers, SupplierDepositVoucherDownload

urlpatterns = [
    path("supplier-deposits/<int:entry_id>/vouchers/", SupplierDepositVouchers.as_view()),
    path("supplier-deposits/<int:entry_id>/vouchers/<int:voucher_id>/download/", SupplierDepositVoucherDownload.as_view()),
    path("costs/<str:kind>/<int:pk>/settlements/<int:revision_id>/vouchers/",
         PaymentVouchers.as_view(), name="sc2-settlement-vouchers"),
    path("costs/<str:kind>/<int:pk>/settlements/<int:revision_id>/vouchers/<int:voucher_id>/download/",
         PaymentVoucherDownload.as_view(), name="sc2-settlement-voucher-download"),
    path("costs/<str:kind>/<int:pk>/payments/<int:payment_id>/vouchers/",
         PaymentRecordVouchers.as_view(), name="sc2-payment-vouchers"),
    path("costs/<str:kind>/<int:pk>/payments/<int:payment_id>/vouchers/<int:voucher_id>/download/",
         PaymentRecordVoucherDownload.as_view(), name="sc2-payment-voucher-download"),
]
