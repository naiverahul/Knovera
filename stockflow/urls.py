from django.conf import settings
from django.conf.urls.static import static
from django.contrib.auth import views as auth_views
from django.urls import path
from django.views.generic import RedirectView

from core import api, views, views_auth

urlpatterns = [
    # Stockflow User Manager replaces Django's /admin/ screen
    path("admin/", RedirectView.as_view(pattern_name="user-list", permanent=False)),

    # Auth
    path("login/", views_auth.StockflowLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(next_page="login"), name="logout"),
    path("login/2fa/", views_auth.two_factor_verify, name="two-factor-verify"),

    # Security / devices
    path("security/", views_auth.security_home, name="security-home"),
    path("security/2fa/setup/", views_auth.two_factor_setup, name="two-factor-setup"),
    path("security/2fa/disable/", views_auth.two_factor_disable, name="two-factor-disable"),
    path("security/2fa/recovery-codes/", views_auth.recovery_codes_regenerate, name="recovery-codes"),
    path("security/sessions/<int:pk>/revoke/", views_auth.session_revoke, name="session-revoke"),
    path("security/sessions/revoke-others/", views_auth.session_revoke_others, name="session-revoke-others"),
    path("security/trusted/<int:pk>/forget/", views_auth.trusted_device_revoke, name="trusted-device-forget"),
    path("settings/devices/", views_auth.device_list, name="device-list"),
    path("settings/users/<int:pk>/reset-2fa/", views_auth.user_two_factor_reset, name="user-2fa-reset"),

    # App
    path("", views.dashboard, name="dashboard"),
    path("parties/", views.party_list, name="party-list"),
    path("parties/new/", views.party_form, name="party-new"),
    path("parties/<int:pk>/edit/", views.party_form, name="party-edit"),
    path("parties/<int:pk>/delete/", views.party_delete, name="party-delete"),
    path("parties/<int:pk>/print/", views.party_print, name="party-print"),
    path("parties/<int:pk>/ledger/", views.party_ledger, name="party-ledger"),
    path("parties/check-code/", views.party_check_code, name="party-check-code"),
    path("products/", views.product_list, name="product-list"),
    path("products/new/", views.product_form, name="product-new"),
    path("products/<int:pk>/edit/", views.product_form, name="product-edit"),
    path("products/<int:pk>/delete/", views.product_delete, name="product-delete"),
    path("products/<int:pk>/prices/", views.product_price_history, name="product-price-history"),
    path("products/<int:pk>/prices/add/", views.product_price_add, name="product-price-add"),
    path("products/print/", views.product_print_list, name="product-print"),
    path("units/new/", views.unit_create, name="unit-new"),

    path("categories/", views.category_list, name="product-category-list"),
    path("categories/new/", views.category_new, name="product-category-new"),
    path("categories/<int:pk>/delete/", views.category_delete, name="product-category-delete"),
    path("categories/<int:pk>/goods-type/", views.category_set_goods_type, name="product-category-goods-type"),
    path("categories/<int:pk>/sheet/", views.rate_sheet_designer, name="rate-sheet-design"),
    path("categories/<int:pk>/sheet/save/", views.rate_sheet_save, name="rate-sheet-save"),
    path("rate-card/", views.rate_card, name="rate-card"),
    path("rate/eval/", views.rate_eval, name="rate-eval"),

    path("vouchers/<str:vtype>/", views.voucher_list, name="voucher-list"),
    path("vouchers/<str:vtype>/new/", views.voucher_form, name="voucher-new"),
    path("vouchers/<str:vtype>/<int:pk>/", views.voucher_form, name="voucher-edit"),
    path("vouchers/<str:vtype>/<int:pk>/delete/", views.voucher_delete, name="voucher-delete"),
    path("vouchers/<str:vtype>/<int:pk>/print/", views.voucher_print, name="voucher-print"),
    path("banks/", views.bank_list, name="bank-list"),
    path("banks/new/", views.bank_form, name="bank-new"),
    path("banks/<int:pk>/", views.bank_form, name="bank-edit"),
    path("banks/<int:pk>/delete/", views.bank_delete, name="bank-delete"),
    path("api/receipt/bills/<int:party_id>/", views.receipt_party_bills, name="receipt-party-bills"),

    path("purchases/", views.purchase_list, name="purchase-list"),
    path("purchases/new/", views.purchase_form, name="purchase-new"),
    path("purchases/<int:pk>/", views.purchase_form, name="purchase-edit"),
    path("purchases/<int:pk>/delete/", views.purchase_delete, name="purchase-delete"),
    path("purchases/<int:pk>/print/", views.purchase_print, name="purchase-print"),
    path("purchases/accounts/", views.purchase_account_list, name="purchase-accounts"),
    path("purchases/charges/", views.purchase_charge_list, name="purchase-charges"),

    path("production/", views.production_list, name="production-list"),
    path("production/new/", views.production_form, name="production-new"),
    path("production/profile/<int:pk>/", views.production_product_profile, name="production-profile"),
    path("production/<int:pk>/", views.production_form, name="production-edit"),
    path("production/<int:pk>/delete/", views.production_delete, name="production-delete"),
    path("production/<int:pk>/print/", views.production_print, name="production-print"),

    path("dispatch/", views.dispatch_list, name="dispatch-list"),
    path("dispatch/new/", views.dispatch_form, name="dispatch-new"),
    path("dispatch/<int:pk>/", views.dispatch_detail, name="dispatch-detail"),
    path("dispatch/<int:pk>/edit/", views.dispatch_form, name="dispatch-edit"),
    path("dispatch/<int:pk>/print/", views.dispatch_print, name="dispatch-print"),
    path("dispatch/<int:pk>/print/<str:doc>/", views.dispatch_print),  # old URLs → slip only
    path("dispatch/<int:pk>/make-bill/", views.dispatch_to_bill_ui, name="dispatch-make-bill"),
    path("dispatch/<int:pk>/cancel/", views.dispatch_cancel, name="dispatch-cancel"),

    path("booking/", views.booking_list, name="booking-list"),
    path("booking/new/", views.booking_form, name="booking-new"),
    path("booking/<int:pk>/", views.booking_detail, name="booking-detail"),
    path("booking/<int:pk>/cancel/", views.booking_cancel, name="booking-cancel"),
    path("booking/<int:pk>/confirm/", views.booking_confirm, name="booking-confirm"),
    path("booking/<int:pk>/dispatch/", views.booking_to_dispatch, name="booking-to-dispatch"),
    path("booking/<int:pk>/print/", views.booking_print, name="booking-print"),
    path("materials/", views.material_dashboard, name="material-dashboard"),

    path("bills/", views.bill_list, name="bill-list"),
    path("bills/new/", views.bill_form, name="bill-new"),
    path("bills/party-rates/<int:party_id>/", views.bill_party_rates, name="bill-party-rates"),
    path("bills/<int:pk>/", views.bill_form, name="bill-edit"),
    path("bills/<int:pk>/delete/", views.bill_delete, name="bill-delete"),
    path("bills/<int:pk>/print/", views.bill_print, name="bill-print"),

    path("gate/", views.gate_scan_page, name="gate-scan-page"),

    path("reports/sales/", views.report_sales, name="report-sales"),
    path("reports/stock/", views.report_stock, name="report-stock"),
    path("reports/stock-ledger/", views.report_stock_ledger, name="report-stock-ledger"),
    path("reports/negative-stock/", views.report_negative_stock, name="report-negative-stock"),
    path("reports/stock-summary/", views.report_stock_summary, name="report-stock-summary"),
    path("reports/stock-day-book/", views.report_stock_day_book, name="report-stock-day-book"),
    path("reports/stock-value/", views.report_stock_value, name="report-stock-value"),
    path("reports/stock-under/", views.report_stock_under, name="report-stock-under"),
    path("reports/stock-over/", views.report_stock_over, name="report-stock-over"),
    path("reports/stock-aging/", views.report_stock_aging, name="report-stock-aging"),
    path("reports/loss/", views.report_loss, name="report-loss"),
    path("reports/cost-margin/", views.report_cost_margin, name="report-cost-margin"),
    path("reports/gst/", views.report_gst, name="report-gst"),
    path("reports/pending-slips/", views.report_pending_slips, name="report-pending-slips"),
    path("reports/dispatch/", views.report_dispatch, name="report-dispatch"),
    path("reports/booking-pnl/", views.report_booking_pnl, name="report-booking-pnl"),
    path("reports/booking-ledger/", views.report_booking_ledger, name="report-booking-ledger"),
    path("reports/customer-ledger/", views.report_customer_ledger, name="report-customer-ledger"),
    path("reports/receivable-statement/", views.report_receivable_statement, name="report-receivable-statement"),
    path("reports/receivable-summary/", views.report_receivable_summary, name="report-receivable-summary"),
    path("reports/age-analysis/", views.report_age_analysis, name="report-age-analysis"),
    path("reports/invoice-outstanding/", views.report_invoice_outstanding, name="report-invoice-outstanding"),
    path("reports/customer-grading/", views.report_customer_grading, name="report-customer-grading"),
    path("reports/customer-outstanding-days/", views.report_customer_outstanding_days, name="report-customer-outstanding-days"),
    path("reports/supplier-ledger/", views.report_supplier_ledger, name="report-supplier-ledger"),
    path("reports/payable-statement/", views.report_payable_statement, name="report-payable-statement"),
    path("reports/payable-summary/", views.report_payable_summary, name="report-payable-summary"),
    path("reports/supplier-age-analysis/", views.report_supplier_age_analysis, name="report-supplier-age-analysis"),
    path("reports/supplier-invoice-outstanding/", views.report_supplier_invoice_outstanding, name="report-supplier-invoice-outstanding"),
    path("reports/supplier-outstanding-days/", views.report_supplier_outstanding_days, name="report-supplier-outstanding-days"),
    path("reports/backups/", views.report_backups, name="report-backups"),

    path("notifications/", views.notification_list, name="notifications"),
    path("notifications/mark-all-read/", views.notification_mark_all_read, name="notifications-mark-all"),
    path("notifications/<int:pk>/read/", views.notification_mark_read, name="notification-read"),

    path("settings/company/", views.company_settings, name="company-settings"),
    path("settings/pdf-formats/", views.bill_format_list, name="bill-format-list"),
    path("settings/pdf-formats/<int:pk>/design/", views.bill_format_designer, name="bill-format-design"),
    path("settings/pdf-formats/<int:pk>/save/", views.bill_format_save, name="bill-format-save"),
    path("settings/pdf-formats/<int:pk>/upload/", views.bill_format_upload, name="bill-format-upload"),
    path("settings/pdf-formats/<int:pk>/<str:action>/", views.bill_format_action, name="bill-format-action"),
    path("utility/einvoice-json/", views.einvoice_bulk_json, name="einvoice-bulk-json"),
    path("settings/users/", views.user_list, name="user-list"),
    path("settings/users/new/", views.user_form, name="user-new"),
    path("settings/users/<int:pk>/edit/", views.user_form, name="user-edit"),
    path("settings/users/<int:pk>/delete/", views.user_delete, name="user-delete"),

    # Machine APIs
    path("api/scale/print/", api.scale_print, name="scale-print"),
    path("api/gate/lookup/", api.gate_lookup, name="gate-lookup"),
    path("api/gate/scan/", api.gate_scan, name="gate-scan"),
    path("api/dispatch/<int:dispatch_id>/bill/", api.dispatch_to_bill, name="dispatch-to-bill"),
    path("api/backup/report/", api.backup_report, name="backup-report"),
    path(
        "api/raw-material-price/<str:product_code>/history/",
        api.raw_material_price_history,
        name="raw-material-price-history",
    ),
    path("api/booking/default-rate/", api.booking_default_rate, name="booking-default-rate"),
    path("api/booking/standing/", api.booking_standing, name="booking-standing"),
    path("api/booking/", api.booking_create, name="booking-create"),
    path("api/booking/<int:pk>/", api.booking_reserve, name="booking-api-detail"),
    path("api/booking/<int:pk>/reserve/", api.booking_reserve, name="booking-reserve"),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
