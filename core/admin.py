from django.contrib import admin
from django.db.models import DecimalField, OuterRef, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from decimal import Decimal

from .stock import StockQty
from .models import (
    AppNotification,
    BackupRun,
    BankAccount,
    Bill,
    BillFormat,
    BillLine,
    BillPackingLine,
    Booking,
    BookingLine,
    BomLine,
    CompanyProfile,
    Dispatch,
    DispatchLine,
    EntryBatch,
    PackingMaterial,
    PackingTransaction,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    PartyVoucherLine,
    Product,
    ProductionEntry,
    ProductionEntryLine,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    PurchaseChargeLine,
    PurchaseLine,
    RawMaterialPrice,
    StockLedger,
    Unit,
    WeighLine,
)


@admin.register(CompanyProfile)
class CompanyProfileAdmin(admin.ModelAdmin):
    list_display = ("name", "gstin", "state_code")


@admin.register(BankAccount)
class BankAccountAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "bank_name", "branch", "account_no", "ifsc", "is_active", "sort_order")
    search_fields = ("code", "name", "bank_name", "account_no", "ifsc")
    list_filter = ("is_active", "bank_name")
    readonly_fields = ("code",)


class PartyVoucherLineInline(admin.TabularInline):
    model = PartyVoucherLine
    extra = 0


class PartyVoucherBillAdjustInline(admin.TabularInline):
    model = PartyVoucherBillAdjust
    extra = 0


@admin.register(PartyVoucher)
class PartyVoucherAdmin(admin.ModelAdmin):
    list_display = ("voucher_no", "voucher_type", "party", "voucher_date", "amount", "deposit", "mode", "reference")
    list_filter = ("voucher_type", "deposit", "mode")
    search_fields = ("voucher_no", "party__name", "reference")
    inlines = [PartyVoucherLineInline, PartyVoucherBillAdjustInline]


class PurchaseLineInline(admin.TabularInline):
    model = PurchaseLine
    extra = 1


class PurchaseChargeLineInline(admin.TabularInline):
    model = PurchaseChargeLine
    extra = 0


@admin.register(PurchaseAccount)
class PurchaseAccountAdmin(admin.ModelAdmin):
    list_display = ("name", "tax_type", "region", "gst_percent", "is_active", "sort_order")
    list_filter = ("tax_type", "region", "is_active")
    search_fields = ("name",)


@admin.register(PurchaseChargeAccount)
class PurchaseChargeAccountAdmin(admin.ModelAdmin):
    list_display = ("name", "percent", "before_after", "add_less", "is_tax", "is_active", "sort_order")
    list_filter = ("is_tax", "before_after", "is_active")
    search_fields = ("name",)


@admin.register(Purchase)
class PurchaseAdmin(admin.ModelAdmin):
    list_display = ("purchase_no", "party", "purchase_date", "sub_total", "tax_amount", "grand_total")
    inlines = [PurchaseLineInline, PurchaseChargeLineInline]
    readonly_fields = (
        "purchase_no", "sub_total", "other_charges_bt", "taxable",
        "tax_amount", "other_charges_at", "round_off_amount", "grand_total",
    )


class BomLineInline(admin.TabularInline):
    model = BomLine
    fk_name = "finished_product"
    extra = 1


@admin.register(Unit)
class UnitAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "is_weight", "is_standard", "is_active")
    list_filter = ("is_weight", "is_standard", "is_active")
    search_fields = ("code", "name")


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = ("code", "product_type", "name", "unit", "party", "hsn_code", "gst_percent", "stock_qty_display", "is_active")
    list_filter = ("product_type", "unit", "is_active")
    list_select_related = ("unit", "party")
    search_fields = ("name", "code", "party__name", "party__code", "hsn_code")
    readonly_fields = ("code",)
    autocomplete_fields = ("party", "unit")
    inlines = [BomLineInline]

    def get_queryset(self, request):
        sub = (
            StockLedger.objects.filter(product_id=OuterRef("pk"))
            .values("product_id")
            .annotate(q=Sum(StockQty.row_qty_expr()))
            .values("q")
        )
        return super().get_queryset(request).annotate(
            _stock_qty=Coalesce(
                Subquery(sub, output_field=DecimalField(max_digits=14, decimal_places=3)),
                Value(Decimal("0"), output_field=DecimalField(max_digits=14, decimal_places=3)),
            )
        )

    @admin.display(description="Stock qty", ordering="_stock_qty")
    def stock_qty_display(self, obj):
        return obj._stock_qty


@admin.register(Party)
class PartyAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "party_type", "city", "gstin", "mobile", "opening_balance", "is_active")
    list_filter = ("party_type", "is_active", "city")
    search_fields = ("name", "code", "gstin", "city", "mobile")


class WeighLineInline(admin.TabularInline):
    model = WeighLine
    extra = 0
    readonly_fields = ("units", "weight_kg", "entry_mode", "is_remainder", "created_at")
    can_delete = False


@admin.register(EntryBatch)
class EntryBatchAdmin(admin.ModelAdmin):
    list_display = ("id", "product", "station", "status", "total_units_display", "total_kg_display", "opened_at", "closed_at")
    list_filter = ("status", "product")
    list_select_related = ("product",)
    inlines = [WeighLineInline]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(
            _total_units=Coalesce(Sum("weigh_lines__units"), Value(0)),
            _total_kg=Coalesce(
                Sum("weigh_lines__weight_kg"),
                Value(Decimal("0"), output_field=DecimalField(max_digits=14, decimal_places=3)),
            ),
        )

    @admin.display(description="Total units", ordering="_total_units")
    def total_units_display(self, obj):
        return obj._total_units

    @admin.display(description="Total kg", ordering="_total_kg")
    def total_kg_display(self, obj):
        return obj._total_kg


class ProductionEntryLineInline(admin.TabularInline):
    model = ProductionEntryLine
    extra = 0
    fields = ("product", "qty", "packing_material", "reel_qty", "remarks", "sort_order")


@admin.register(ProductionEntry)
class ProductionEntryAdmin(admin.ModelAdmin):
    list_display = ("doc_no", "entry_date", "remarks", "created_at")
    search_fields = ("doc_no", "remarks")
    inlines = [ProductionEntryLineInline]


class DispatchLineInline(admin.TabularInline):
    model = DispatchLine
    extra = 1


@admin.register(Dispatch)
class DispatchAdmin(admin.ModelAdmin):
    list_display = ("slip_no", "party", "transport_name", "vehicle_number", "status", "is_billed", "gate_confirm_method", "created_at", "gated_at")
    list_filter = ("status", "gate_confirm_method")
    list_select_related = ("party", "bill")
    search_fields = ("slip_no", "party__name", "vehicle_number")
    inlines = [DispatchLineInline]
    readonly_fields = ("qr_token", "slip_no", "gated_at", "gated_by", "gate_confirm_method")

    @admin.display(boolean=True, description="Billed")
    def is_billed(self, obj):
        return obj.is_billed


class BillLineInline(admin.TabularInline):
    model = BillLine
    extra = 1


class BillPackingLineInline(admin.TabularInline):
    model = BillPackingLine
    extra = 0


@admin.register(Bill)
class BillAdmin(admin.ModelAdmin):
    list_display = ("bill_no", "party", "bill_date", "sub_total", "tax_amount", "grand_total")
    search_fields = ("bill_no", "party__name")
    inlines = [BillLineInline, BillPackingLineInline]
    readonly_fields = ("bill_no", "sub_total", "tax_amount", "grand_total")


@admin.register(BillFormat)
class BillFormatAdmin(admin.ModelAdmin):
    list_display = ("name", "is_default", "header_height_mm", "footer_height_mm", "updated_at")
    readonly_fields = ("updated_at",)


@admin.register(PackingMaterial)
class PackingMaterialAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "short_label", "sort_order", "is_active")
    list_filter = ("is_active",)
    search_fields = ("code", "name", "short_label")


@admin.register(PackingTransaction)
class PackingTransactionAdmin(admin.ModelAdmin):
    list_display = (
        "created_at", "packing_material", "party", "quantity",
        "actual_weight_kg", "transaction_type",
    )
    list_filter = ("transaction_type", "packing_material")
    search_fields = ("note", "packing_material__code", "party__name")
    readonly_fields = [f.name for f in PackingTransaction._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(StockLedger)
class StockLedgerAdmin(admin.ModelAdmin):
    list_display = ("created_at", "product", "qty", "unit_code", "reason", "entry_mode")
    list_filter = ("reason", "entry_mode", "product")
    readonly_fields = [f.name for f in StockLedger._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BackupRun)
class BackupRunAdmin(admin.ModelAdmin):
    list_display = ("started_at", "result", "dump_size_bytes", "pendrive_verified", "restore_test_passed", "s3_uploaded")
    list_filter = ("result",)
    readonly_fields = [f.name for f in BackupRun._meta.fields]


@admin.register(AppNotification)
class AppNotificationAdmin(admin.ModelAdmin):
    list_display = ("created_at", "kind", "title", "priority", "is_read")
    list_filter = ("kind", "is_read", "priority")
    search_fields = ("title", "message")
    readonly_fields = ("created_at",)


@admin.register(RawMaterialPrice)
class RawMaterialPriceAdmin(admin.ModelAdmin):
    list_display = ("effective_from", "product", "qty", "rate", "source", "note")
    list_filter = ("source", "effective_from")
    search_fields = ("product__code", "product__name", "note")
    autocomplete_fields = ("product",)
    raw_id_fields = ("purchase_line",)
    readonly_fields = ("created_at",)


class BookingLineInline(admin.TabularInline):
    model = BookingLine
    extra = 0
    raw_id_fields = ("product",)


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ("booking_no", "booking_date", "party", "kind", "status", "dispatch")
    list_filter = ("kind", "status", "booking_date")
    search_fields = ("booking_no", "party__name", "party__code")
    inlines = [BookingLineInline]
    readonly_fields = ("booking_no", "reserved_at", "fulfilled_at", "created_at")


from .expense_models import (
    CommissionEntry,
    ElectricityBill,
    Employee,
    ExpenseAudit,
    ExpenseLedger,
    OtherExpense,
    SalaryEntry,
    SalesPerson,
)


@admin.register(Employee)
class EmployeeAdmin(admin.ModelAdmin):
    list_display = ("employee_no", "name", "employment_type", "status", "joining_date")
    list_filter = ("status", "employment_type")
    search_fields = ("employee_no", "name", "mobile")
    readonly_fields = ("employee_no", "created_at", "updated_at")


@admin.register(SalaryEntry)
class SalaryEntryAdmin(admin.ModelAdmin):
    list_display = ("entry_no", "employee", "kind", "period_start", "net_salary", "payment_status")
    list_filter = ("kind", "payment_status")
    search_fields = ("entry_no", "employee__name")
    readonly_fields = ("entry_no", "created_at", "updated_at")


@admin.register(ElectricityBill)
class ElectricityBillAdmin(admin.ModelAdmin):
    list_display = ("bill_no", "bill_date", "provider", "bill_amount", "due_date", "payment_status")
    list_filter = ("payment_status",)
    search_fields = ("bill_no", "bill_number", "provider")
    readonly_fields = ("bill_no", "created_at", "updated_at")


@admin.register(SalesPerson)
class SalesPersonAdmin(admin.ModelAdmin):
    list_display = ("salesperson_no", "name", "area", "status")
    list_filter = ("status",)
    search_fields = ("salesperson_no", "name", "mobile")
    readonly_fields = ("salesperson_no", "created_at", "updated_at")


@admin.register(CommissionEntry)
class CommissionEntryAdmin(admin.ModelAdmin):
    list_display = ("entry_no", "salesperson", "commission_amount", "payment_status")
    list_filter = ("payment_status",)
    readonly_fields = ("entry_no", "created_at", "updated_at")


@admin.register(OtherExpense)
class OtherExpenseAdmin(admin.ModelAdmin):
    list_display = ("expense_no", "expense_date", "detail", "amount", "payment_status")
    list_filter = ("category", "payment_status")
    readonly_fields = ("expense_no", "created_at", "updated_at")


@admin.register(ExpenseLedger)
class ExpenseLedgerAdmin(admin.ModelAdmin):
    list_display = ("expense_no", "expense_date", "category", "amount", "source_type", "is_cancelled")
    list_filter = ("category", "source_type", "is_cancelled")
    search_fields = ("expense_no", "reference", "paid_to")
    readonly_fields = ("expense_no", "source_key", "created_at", "updated_at")


@admin.register(ExpenseAudit)
class ExpenseAuditAdmin(admin.ModelAdmin):
    list_display = ("created_at", "ledger", "action", "field")
    list_filter = ("action",)
    readonly_fields = ("created_at",)
