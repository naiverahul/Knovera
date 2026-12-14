import json

from django import forms
from django.forms import inlineformset_factory
from decimal import Decimal

from django.utils import timezone

from .models import (
    BomLine,
    Bill,
    BillChargeLine,
    BillFormat,
    BillLine,
    BankAccount,
    CompanyProfile,
    Dispatch,
    DispatchLine,
    EmptyReturn,
    EmptyReturnLine,
    Party,
    PartyVoucher,
    PartyVoucherBillAdjust,
    PartyVoucherLine,
    PackingMaterial,
    Product,
    ProductCategory,
    ProductionEntry,
    ProductionEntryLine,
    Purchase,
    PurchaseAccount,
    PurchaseChargeAccount,
    PurchaseChargeLine,
    PurchaseLine,
    Unit,
    normalize_vehicle_number,
    vehicle_number_validator,
)


class PartyForm(forms.ModelForm):
    class Meta:
        model = Party
        fields = [
            "name", "party_type",
            "address_line1", "address_line2", "address_line3",
            "phone", "fax", "mobile", "email", "telex",
            "city", "state", "pin",
            "opening_amount", "opening_side",
            "credit_days", "interest_percent", "credit_limit",
            "aadhar", "cst_no", "pan_no", "tin_no",
            "gstin", "gst_applicable_date", "category", "state_code",
            "bank", "transport", "contact_person",
            "is_active",
        ]
        widgets = {
            "gst_applicable_date": forms.DateInput(attrs={"type": "date"}),
            "opening_amount": forms.NumberInput(attrs={"step": "0.01"}),
            "interest_percent": forms.NumberInput(attrs={"step": "0.01"}),
            "credit_limit": forms.NumberInput(attrs={"step": "0.01"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.fields:
            if name != "is_active":
                self.fields[name].required = False
        self.fields["name"].required = True
        # Prefill opening_amount/side from signed opening_balance when editing
        if self.instance and self.instance.pk:
            bal = self.instance.opening_balance or Decimal("0")
            if "opening_amount" not in self.data:
                self.fields["opening_amount"].initial = abs(bal)
                self.fields["opening_side"].initial = "Cr" if bal < 0 else "Dr"
            if not self.instance.address_line1 and self.instance.address:
                lines = self.instance.address.splitlines()
                self.fields["address_line1"].initial = lines[0] if len(lines) > 0 else ""
                self.fields["address_line2"].initial = lines[1] if len(lines) > 1 else ""
                self.fields["address_line3"].initial = lines[2] if len(lines) > 2 else ""

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Name is required.")
        return name.upper()


class ProductForm(forms.ModelForm):
    class Meta:
        model = Product
        fields = [
            "stage", "can_buy", "can_make", "can_sell",
            "product_type", "party", "category", "name", "unit", "unit_weight_kg",
            "metal", "size_sqmm", "cores", "coil_length_m", "cu_kg_per_km",
            "pack_qty", "std_cost", "min_cover_months",
            "hsn_code", "gst_percent", "is_active",
        ]
        labels = {
            "stage": "Stage",
            "can_buy": "Buy",
            "can_make": "Make",
            "can_sell": "Sell",
            "product_type": "Type",
            "party": "Linked party",
            "category": "Category",
            "unit_weight_kg": "Weight (kg)",
            "unit": "Unit",
            "hsn_code": "HSN",
            "gst_percent": "GST %",
            "min_cover_months": "Min stock (months)",
        }
        help_texts = {
            "party": "Required for customised products.",
            "unit_weight_kg": "Optional.",
            "can_buy": "", "can_make": "", "can_sell": "",
        }
        widgets = {
            "unit_weight_kg": forms.NumberInput(attrs={"step": "0.001", "placeholder": "Optional"}),
            "gst_percent": forms.NumberInput(attrs={"step": "0.01"}),
            "size_sqmm": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "cores": forms.NumberInput(attrs={"step": "1", "min": "1"}),
            "coil_length_m": forms.NumberInput(attrs={"step": "1", "min": "1"}),
            "cu_kg_per_km": forms.NumberInput(attrs={"step": "0.001", "min": "0"}),
            "pack_qty": forms.NumberInput(attrs={"step": "0.001", "min": "0"}),
            "std_cost": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            "min_cover_months": forms.NumberInput(attrs={"step": "0.1", "min": "0"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        Unit.ensure_standards()
        self.fields["stage"].required = True
        self.fields["stage"].choices = [("", "— select stage —")] + list(Product.Stage.choices)
        if not self.instance.pk and not self.is_bound:
            # Flag defaults are re-applied client-side when the stage changes.
            self.fields["stage"].initial = ""
        if self.instance.pk and not self.instance.stage:
            self.initial["stage"] = self.instance.resolve_stage()
        for flag in ("can_buy", "can_make", "can_sell"):
            self.fields[flag].required = False
        self.fields["metal"].required = False
        self.fields["party"].queryset = Party.objects.filter(is_active=True).order_by("name")
        self.fields["party"].required = False
        self.fields["party"].empty_label = "— Select customer or supplier —"
        self.fields["category"].queryset = ProductCategory.objects.filter(is_active=True)
        self.fields["category"].required = False
        self.fields["category"].widget = forms.HiddenInput()
        self.fields["unit"].queryset = Unit.objects.filter(is_active=True).order_by("code")
        self.fields["unit"].required = True
        self.fields["unit_weight_kg"].required = False
        if not self.instance.pk and not self.initial.get("unit"):
            self.fields["unit"].initial = Unit.get_nos()
        if self.instance and self.instance.pk:
            self.fields["product_type"].disabled = True

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Name is required.")
        return name

    def clean(self):
        cleaned = super().clean()
        if self.instance and self.instance.pk:
            cleaned["product_type"] = self.instance.product_type
        ptype = cleaned.get("product_type") or Product.ProductType.STANDARD
        party = cleaned.get("party")
        if ptype == Product.ProductType.CUSTOMISED:
            if not party:
                self.add_error("party", "Select a customer or supplier for this customised product.")
        else:
            cleaned["party"] = None
        if cleaned.get("stage") and cleaned["stage"] not in Product.WIRE_STAGES:
            for name in ("size_sqmm", "cores", "coil_length_m", "cu_kg_per_km"):
                cleaned[name] = None
        return cleaned


class UnitForm(forms.ModelForm):
    class Meta:
        model = Unit
        fields = ["code", "name", "is_weight", "uqc"]
        labels = {"is_weight": "Weight unit (stock in kg)"}
        widgets = {
            "code": forms.TextInput(attrs={"placeholder": "e.g. COIL", "maxlength": 16}),
            "name": forms.TextInput(attrs={"placeholder": "Display name"}),
        }

    def clean_code(self):
        code = (self.cleaned_data.get("code") or "").strip().upper()
        if not code:
            raise forms.ValidationError("Code required.")
        if Unit.objects.filter(code__iexact=code).exists():
            raise forms.ValidationError(f"Unit {code} already exists.")
        return code


class BomLineForm(forms.ModelForm):
    """Composition row. Blank extra rows stay valid; a picked raw needs a qty.

    Qty is optional on the widget so an untouched extra row does not block
    save. Django then skips model null checks for that empty value, and a
    row with a raw material and no qty would INSERT NULL and 500.
    """

    class Meta:
        model = BomLine
        fields = ["raw_material", "qty_per_unit"]

    def clean(self):
        cleaned = super().clean()
        if self.errors:
            return cleaned
        raw = cleaned.get("raw_material")
        qty = cleaned.get("qty_per_unit")
        if raw is None and qty is None:
            return cleaned
        if raw is None:
            self.add_error("raw_material", "Pick a raw material.")
        if qty is None:
            self.add_error("qty_per_unit", "Add qty.")
        return cleaned


BomFormSet = inlineformset_factory(
    Product, BomLine, form=BomLineForm, fk_name="finished_product",
    fields=["raw_material", "qty_per_unit"], extra=1, can_delete=True,
)


class VoucherForm(forms.ModelForm):
    class Meta:
        model = PartyVoucher
        fields = [
            "party", "voucher_date", "amount", "deposit", "bank",
            "mode", "reference", "against", "note",
        ]
        widgets = {"voucher_date": forms.DateInput(attrs={"type": "date"})}

    def __init__(self, *args, voucher_type=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["bank"].queryset = BankAccount.objects.filter(is_active=True)
        self.fields["bank"].required = False
        self.fields["party"].required = False
        if voucher_type in (PartyVoucher.Type.RECEIPT, PartyVoucher.Type.PAYMENT):
            self.fields["party"].queryset = Party.objects.filter(
                party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH, Party.Type.SUPPLIER],
                is_active=True,
            )
            self.fields["party"].required = False


class BankAccountForm(forms.ModelForm):
    class Meta:
        model = BankAccount
        fields = [
            "name", "bank_name", "branch", "account_no", "ifsc",
            "account_type", "holder_name", "is_active", "sort_order",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["name"].label = "Account"
        self.fields["bank_name"].label = "Bank name"
        self.fields["account_no"].label = "Account number"
        self.fields["ifsc"].label = "IFSC"
        self.fields["holder_name"].label = "Account holder"
        self.fields["account_type"].label = "A/c type"
        for f in ("name", "bank_name"):
            self.fields[f].required = True


class PartyVoucherLineForm(forms.ModelForm):
    account_key = forms.CharField(required=False)

    class Meta:
        model = PartyVoucherLine
        fields = ["amount", "narration", "sort_order"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            if self.instance.party_id:
                self.fields["account_key"].initial = f"party:{self.instance.party_id}"
            elif self.instance.ledger_account_id:
                self.fields["account_key"].initial = f"ledger:{self.instance.ledger_account_id}"

    def clean(self):
        cleaned = super().clean()
        if self.cleaned_data.get("DELETE"):
            return cleaned
        key = (cleaned.get("account_key") or "").strip()
        amount = cleaned.get("amount")
        if not amount and not key:
            return cleaned
        if not key:
            raise forms.ValidationError("Account required on each line.")
        if not amount:
            raise forms.ValidationError("Amount required on each line.")
        kind, _, raw_id = key.partition(":")
        try:
            pk = int(raw_id)
        except ValueError as exc:
            raise forms.ValidationError("Bad account key.") from exc
        cleaned["_party"] = None
        cleaned["_ledger"] = None
        if kind == "party":
            cleaned["_party"] = Party.objects.filter(pk=pk, is_active=True).first()
            if not cleaned["_party"]:
                raise forms.ValidationError("Party not found.")
        elif kind == "ledger":
            cleaned["_ledger"] = PurchaseAccount.objects.filter(pk=pk, is_active=True).first()
            if not cleaned["_ledger"]:
                raise forms.ValidationError("Ledger account not found.")
        else:
            raise forms.ValidationError("Account must be party:… or ledger:…")
        self.instance.party = cleaned["_party"]
        self.instance.ledger_account = cleaned["_ledger"]
        return cleaned

    def save(self, commit=True):
        obj = super().save(commit=False)
        obj.party = self.cleaned_data.get("_party")
        obj.ledger_account = self.cleaned_data.get("_ledger")
        if commit:
            obj.save()
        return obj


PartyVoucherLineFormSet = inlineformset_factory(
    PartyVoucher, PartyVoucherLine, form=PartyVoucherLineForm,
    extra=0, can_delete=True, min_num=0, validate_min=False,
)


class PartyVoucherBillAdjustForm(forms.ModelForm):
    class Meta:
        model = PartyVoucherBillAdjust
        fields = [
            "bill", "purchase", "bill_no", "bill_date", "bill_amt", "due_amt", "adjust_amt", "through",
            "is_auto",
        ]
        widgets = {"bill_date": forms.DateInput(attrs={"type": "date"})}


PartyVoucherBillAdjustFormSet = inlineformset_factory(
    PartyVoucher, PartyVoucherBillAdjust, form=PartyVoucherBillAdjustForm,
    extra=0, can_delete=True,
)


class PurchaseForm(forms.ModelForm):
    class Meta:
        model = Purchase
        fields = [
            "party", "purchase_date", "supplier_bill_no", "purchase_account",
            "gst_percent", "tax_amount",
            "is_cash", "has_orders", "has_challans",
            "description_of_goods", "gr_no", "gr_date",
            "order_no", "order_date", "challan_no", "challan_date",
            "transport", "banker", "salesman", "due_date",
            "detail_notes", "commission", "round_off", "notes",
            "declared_amount", "print_with_rate", "against_purchase",
        ]
        widgets = {
            "purchase_date": forms.DateInput(attrs={"type": "date"}),
            "gr_date": forms.DateInput(attrs={"type": "date"}),
            "order_date": forms.DateInput(attrs={"type": "date"}),
            "challan_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "detail_notes": forms.Textarea(attrs={"rows": 3}),
            "gst_percent": forms.NumberInput(attrs={"step": "0.01", "id": "id_gst_percent"}),
            "tax_amount": forms.NumberInput(attrs={"step": "0.01", "id": "id_tax_amount"}),
            "declared_amount": forms.NumberInput(attrs={"step": "0.01", "id": "id_declared_amount"}),
        }

    def __init__(self, *args, kind="invoice", **kwargs):
        super().__init__(*args, **kwargs)
        self.voucher_kind = kind
        self.fields["party"].queryset = Party.objects.filter(
            party_type__in=[Party.Type.SUPPLIER, Party.Type.BOTH], is_active=True
        )
        self.fields["party"].empty_label = "— select supplier —"
        self.fields["purchase_account"].queryset = PurchaseAccount.objects.filter(is_active=True)
        self.fields["purchase_account"].empty_label = "— select PUR A/c —"
        originals = Purchase.objects.filter(
            doc_type__in=(
                Purchase.DocType.INVOICE,
                Purchase.DocType.SERVICE,
                Purchase.DocType.JOURNAL_CREDIT,
            ),
        ).select_related("party").order_by("-purchase_date", "-id")
        if self.instance.pk:
            originals = originals.exclude(pk=self.instance.pk)
        self.fields["against_purchase"].queryset = originals
        self.fields["against_purchase"].empty_label = "— original purchase —"
        self.fields["against_purchase"].label_from_instance = (
            lambda p: f"{p.purchase_no} · {p.purchase_date:%d/%m/%Y}"
        )
        for name in self.fields:
            if name not in ("is_cash", "has_orders", "has_challans", "round_off", "print_with_rate", "party"):
                self.fields[name].required = False
        self.fields["party"].required = True
        self.fields["purchase_date"].required = True
        if kind in ("service", "debit_no_inv", "journal_credit"):
            self.fields["notes"].widget = forms.Textarea(attrs={"rows": 4})

    def clean_declared_amount(self):
        val = self.cleaned_data.get("declared_amount")
        return val if val is not None else Decimal("0")

    def clean(self):
        data = super().clean()
        against = data.get("against_purchase")
        party = data.get("party")
        if against and party and against.party_id != party.pk:
            self.add_error("against_purchase", "Original purchase must be the same supplier.")
        return data


class PurchaseLineForm(forms.ModelForm):
    # Booking column set to "— no booking —": save must not auto-draw a PO for this line.
    no_booking = forms.BooleanField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = PurchaseLine
        fields = [
            "product", "packing_material", "qty", "actual_weight_kg", "rate",
            "discount_percent", "description", "hsn_code", "gst_percent",
            "rate_calc", "booking_line",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].required = False
        self.fields["packing_material"].required = False
        self.fields["qty"].required = False
        self.fields["rate"].required = False
        self.fields["actual_weight_kg"].required = False
        self.fields["packing_material"].queryset = PackingMaterial.choosable()

    def clean_actual_weight_kg(self):
        val = self.cleaned_data.get("actual_weight_kg")
        return val if val is not None else Decimal("0")

    def clean(self):
        data = super().clean()
        product = data.get("product")
        packing = data.get("packing_material")
        if product and packing:
            raise forms.ValidationError("Set product or packing material, not both.")
        return data


PurchaseLineFormSet = inlineformset_factory(
    Purchase, PurchaseLine, form=PurchaseLineForm,
    extra=0, can_delete=True,
)


PurchaseChargeFormSet = inlineformset_factory(
    Purchase, PurchaseChargeLine,
    fields=["charge_account", "percent", "before_after", "add_less", "amount"],
    extra=0, can_delete=True,
)


class PurchaseAccountForm(forms.ModelForm):
    class Meta:
        model = PurchaseAccount
        fields = ["name", "tax_type", "region", "gst_percent", "is_active", "sort_order"]
        widgets = {
            "gst_percent": forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Name is required.")
        qs = PurchaseAccount.objects.filter(name__iexact=name)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("This PUR A/c name already exists (must be unique).")
        return name


class PurchaseChargeAccountForm(forms.ModelForm):
    class Meta:
        model = PurchaseChargeAccount
        fields = [
            "name", "percent", "before_after", "add_less", "is_tax",
            "expense_kind",
            "einv_treatment", "einv_hsn", "einv_gst_percent", "is_active", "sort_order",
        ]
        widgets = {
            "percent": forms.NumberInput(attrs={"step": "0.01"}),
            "einv_gst_percent": forms.NumberInput(attrs={"step": "0.01"}),
            "einv_hsn": forms.TextInput(attrs={"placeholder": "996511"}),
        }

    def clean(self):
        data = super().clean()
        if data.get("einv_treatment") == PurchaseChargeAccount.EinvTreatment.SERVICE_ITEM:
            if not (data.get("einv_hsn") or "").strip():
                self.add_error("einv_hsn", "A charge billed as its own line needs an HSN / SAC.")
        return data



class DispatchForm(forms.ModelForm):
    slip_date = forms.DateField(
        required=False,
        label="Dispatch date",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
        input_formats=["%Y-%m-%d"],
    )

    class Meta:
        model = Dispatch
        fields = ["party", "transport_name", "vehicle_number", "notes"]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.created_at:
            self.fields["slip_date"].initial = timezone.localtime(self.instance.created_at).date()
        else:
            self.fields["slip_date"].initial = timezone.localdate()
        self.order_fields(["slip_date", "party", "transport_name", "vehicle_number", "notes"])
        self.fields["party"].queryset = Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True
        ).order_by("name")
        self.fields["party"].empty_label = "— select customer —"
        # Manual challan entry still needs transport + Indian vehicle no.
        self.fields["transport_name"].required = True
        self.fields["vehicle_number"].required = True

    def clean_vehicle_number(self):
        raw = normalize_vehicle_number(self.cleaned_data.get("vehicle_number") or "")
        if not raw:
            raise forms.ValidationError("Vehicle number is required.")
        vehicle_number_validator(raw)
        return raw

    def clean_party(self):
        party = self.cleaned_data.get("party")
        if self.instance and self.instance.pk and self.instance.gated_at:
            if party is not None and party.pk != self.instance.party_id:
                raise forms.ValidationError("Cannot change party after gate confirm.")
            return self.instance.party
        return party


class DispatchLineForm(forms.ModelForm):
    packing_payload = forms.CharField(
        required=False,
        widget=forms.HiddenInput(attrs={"class": "dline-packing"}),
    )

    class Meta:
        model = DispatchLine
        fields = ["product", "units", "weight_kg"]
        widgets = {
            "units": forms.NumberInput(attrs={"step": "0.001", "min": "0.001", "class": "dline-units"}),
            "weight_kg": forms.NumberInput(attrs={"step": "0.001", "min": "0", "class": "dline-weight"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.filter(is_active=True).order_by("name")
        self.fields["product"].empty_label = "— Select product —"
        self.fields["units"].required = False
        self.fields["weight_kg"].required = False
        if self.instance and self.instance.pk:
            from .returnable import format_qty

            payload = {}
            for row in self.instance.packing_lines.select_related("packing_material"):
                payload[row.packing_material.code] = {
                    "qty": format_qty(row.qty),
                    "weight": format_qty(row.actual_weight_kg),
                }
            self.fields["packing_payload"].initial = json.dumps(payload)

    def _payload(self, raw):
        from .returnable import parse_packing_payload

        return parse_packing_payload(raw)

    def clean(self):
        from .returnable import packing_weight_from_payload
        from .stock import StockQty

        cleaned = super().clean()
        if cleaned.get("DELETE"):
            cleaned["_packing_payload"] = {}
            return cleaned
        payload = self._payload(cleaned.get("packing_payload"))
        product = cleaned.get("product")
        units = cleaned.get("units")
        weight = cleaned.get("weight_kg")
        if not product:
            if payload:
                raise forms.ValidationError("Pick a product before entering packing qty.")
            if units in (None, "") and weight in (None, ""):
                return cleaned
            raise forms.ValidationError("Pick a product.")
        if StockQty.is_kg(product):
            gross = weight if weight not in (None, "") else units
            if gross in (None, "") or gross <= 0:
                self.add_error("weight_kg", "Gross WT is required.")
                cleaned["_packing_payload"] = {}
                return cleaned
            tare = packing_weight_from_payload(payload)
            net = (gross - tare).quantize(Decimal("0.001"))
            if net <= 0:
                raise forms.ValidationError("Net WT must be greater than zero.")
            cleaned["units"] = net
            cleaned["weight_kg"] = gross
            cleaned["_packing_payload"] = payload
            return cleaned
        if units in (None, "") or units <= 0:
            self.add_error("units", "Qty is required.")
            cleaned["_packing_payload"] = {}
            return cleaned
        cleaned["_packing_payload"] = {}
        return cleaned

    def save(self, commit=True):
        from .returnable import packing_entries, replace_dispatch_line_packing

        instance = super().save(commit=False)
        payload = self.cleaned_data.get("_packing_payload") or {}
        instance._packing_payload = payload
        instance._packing_print = packing_entries(payload)
        if commit:
            instance.save()
            replace_dispatch_line_packing(instance, payload)
        return instance


DispatchLineFormSet = inlineformset_factory(
    Dispatch, DispatchLine,
    form=DispatchLineForm,
    fields=["product", "units", "weight_kg"],
    extra=1,
    can_delete=True,
)


class BillForm(forms.ModelForm):
    """Sales voucher header. ``bill_no`` is pre-filled with the next FY serial
    but stays editable; ``bill_uid`` is never exposed."""

    class Meta:
        model = Bill
        fields = [
            "party", "bill_no", "bill_date", "bill_format", "tax_amount",
            "doc_type", "supply_type", "sales_account", "is_cash", "reel_return",
            "declared_amount", "apply_round_off",
            "against_bill", "against_bill_no", "against_bill_date",
            "consignee_name", "consignee_address", "consignee_gstin",
            "gr_no", "gr_date", "order_no", "order_date",
            "challan_no", "challan_date", "transporter", "salesman",
            "commission", "due_date", "banker", "packet", "weight", "bags",
            "cd_percent", "detail_notes", "notes",
            "country_code", "foreign_currency", "port_code",
        ]
        widgets = {
            "bill_date": forms.DateInput(attrs={"type": "date"}),
            "gr_date": forms.DateInput(attrs={"type": "date"}),
            "order_date": forms.DateInput(attrs={"type": "date"}),
            "challan_date": forms.DateInput(attrs={"type": "date"}),
            "due_date": forms.DateInput(attrs={"type": "date"}),
            "against_bill_date": forms.DateInput(attrs={"type": "date"}),
            "consignee_address": forms.Textarea(attrs={"rows": 2}),
            "detail_notes": forms.Textarea(attrs={"rows": 3}),
            "cd_percent": forms.NumberInput(attrs={"step": "0.01"}),
            "commission": forms.NumberInput(attrs={"step": "0.01"}),
            "declared_amount": forms.NumberInput(attrs={"step": "0.01", "id": "id_declared_amount"}),
            "tax_amount": forms.NumberInput(attrs={"step": "0.01", "id": "id_tax_amount"}),
            "bill_no": forms.TextInput(attrs={"placeholder": "26-27/000001"}),
            "doc_type": forms.HiddenInput(),
            "reel_return": forms.HiddenInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["party"].queryset = Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True
        )
        self.fields["party"].empty_label = "— select customer —"
        for name in self.fields:
            if name not in ("is_cash", "apply_round_off", "party"):
                self.fields[name].required = False
        self.fields["party"].required = True
        self.fields["bill_date"].required = True
        self.fields["bill_format"].queryset = BillFormat.objects.all()
        self.fields["bill_format"].empty_label = "— default format —"
        self.fields["against_bill"].queryset = Bill.objects.filter(
            doc_type__in=(Bill.DocType.INVOICE, Bill.DocType.SERVICE),
        ).select_related("party").order_by("-bill_date", "-id")
        self.fields["against_bill"].empty_label = "— original invoice —"
        accounts = list(Bill.SALES_ACCOUNTS)
        current = (self.instance.sales_account if self.instance.pk else "") or ""
        if current and current not in accounts:
            accounts.append(current)
        self.fields["sales_account"].widget = forms.Select(
            choices=[(a, a) for a in accounts],
        )
        doc = self.initial.get("doc_type") or self.instance.doc_type
        if not self.instance.pk and not self.initial.get("bill_no"):
            preview = Bill.next_bill_no(doc_type=doc)
            self.fields["bill_no"].initial = preview
            if doc in Bill.CREDIT_TYPES:
                self.fields["bill_no"].widget.attrs["placeholder"] = preview
        if not self.instance.pk and not self.initial.get("bill_format"):
            default = BillFormat.objects.filter(is_default=True).first()
            if default:
                self.fields["bill_format"].initial = default.pk
        if not self.instance.pk and not self.initial.get("reel_return"):
            self.fields["reel_return"].initial = "full"

    def clean_reel_return(self):
        value = (self.cleaned_data.get("reel_return") or "").strip()
        doc = self.cleaned_data.get("doc_type") or getattr(self.instance, "doc_type", "")
        if doc != Bill.DocType.CREDIT_NOTE:
            return ""
        if value not in ("empty", "full"):
            return ""
        return value

    def clean_bill_no(self):
        no = (self.cleaned_data.get("bill_no") or "").strip()
        if not no:
            return no
        qs = Bill.objects.filter(bill_no__iexact=no)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError(f"Invoice no. {no} is already used by another bill.")
        return no

    def clean_declared_amount(self):
        amt = self.cleaned_data.get("declared_amount") or Decimal("0")
        if amt < 0:
            raise forms.ValidationError("Amount cannot be negative.")
        return amt


class BillLineForm(forms.ModelForm):
    """Bill line. Packing is entered here only on a bill made without a slip.

    The payload is ``{material_code: {qty, weight}}`` where ``weight`` is the
    total kg (NOS × weight of one packing material), same shape as the
    dispatch line. A bill fetched from a slip ignores it — the slip owns
    packing and the bill only carries its snapshot.
    """

    packing_payload = forms.CharField(
        required=False,
        widget=forms.HiddenInput(attrs={"class": "bline-packing"}),
    )

    class Meta:
        model = BillLine
        fields = [
            "product", "description", "units", "unit_label", "rate",
            "discount_percent", "hsn_code", "gst_percent", "components", "rate_calc",
            "sort_order", "booking_line",
        ]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk:
            from .returnable import format_qty

            self.fields["packing_payload"].initial = json.dumps({
                row.packaging_type.code: {
                    "qty": format_qty(row.qty),
                    "weight": format_qty(row.actual_weight_kg),
                }
                for row in self.instance.packing_items.select_related("packaging_type")
            })

    def clean(self):
        from .returnable import parse_packing_payload

        cleaned = super().clean()
        cleaned["_packing_payload"] = (
            {} if cleaned.get("DELETE")
            else parse_packing_payload(cleaned.get("packing_payload"))
        )
        return cleaned

    def save(self, commit=True):
        instance = super().save(commit=commit)
        instance._packing_payload = self.cleaned_data.get("_packing_payload") or {}
        return instance


BillLineFormSet = inlineformset_factory(
    Bill, BillLine,
    form=BillLineForm,
    fields=[
        "product", "description", "units", "unit_label", "rate",
        "discount_percent", "hsn_code", "gst_percent", "components", "rate_calc",
        "sort_order", "booking_line",
    ],
    extra=0, can_delete=True,
)


BillChargeFormSet = inlineformset_factory(
    Bill, BillChargeLine,
    fields=["charge_account", "percent", "before_after", "add_less", "amount"],
    extra=0, can_delete=True,
)


class BillFormatForm(forms.ModelForm):
    """Name / band heights. The boxes themselves are edited on the preview page."""

    class Meta:
        model = BillFormat
        fields = ["name", "non_gst", "header_height_mm", "footer_height_mm", "page_margin_mm", "is_default"]
        widgets = {
            "header_height_mm": forms.NumberInput(attrs={"step": "0.5", "min": "0", "max": "120"}),
            "footer_height_mm": forms.NumberInput(attrs={"step": "0.5", "min": "0", "max": "120"}),
            "page_margin_mm": forms.NumberInput(attrs={"step": "0.5", "min": "0", "max": "25"}),
        }

    def clean_name(self):
        name = (self.cleaned_data.get("name") or "").strip()
        if not name:
            raise forms.ValidationError("Give the format a name.")
        qs = BillFormat.objects.filter(name__iexact=name)
        if self.instance and self.instance.pk:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise forms.ValidationError("A format with that name already exists.")
        return name


class ProductionEntryLineForm(forms.ModelForm):
    class Meta:
        model = ProductionEntryLine
        fields = ["product", "qty", "remarks", "sort_order", "packing_material", "reel_qty"]
        widgets = {
            "remarks": forms.TextInput(attrs={"maxlength": "200"}),
            "reel_qty": forms.NumberInput(attrs={"min": "1", "step": "1"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["packing_material"].required = False
        self.fields["reel_qty"].required = False
        self.fields["packing_material"].queryset = PackingMaterial.choosable()
        self.fields["packing_material"].empty_label = "— packing material —"

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("DELETE"):
            return cleaned
        material = cleaned.get("packing_material")
        reel_qty = cleaned.get("reel_qty")
        if material and not reel_qty:
            self.add_error("reel_qty", "Enter the number of packing material.")
        if reel_qty and not material:
            self.add_error("packing_material", "Pick the packing material.")
        return cleaned


class ProductionEntryForm(forms.ModelForm):
    class Meta:
        model = ProductionEntry
        fields = ["doc_no", "entry_date", "remarks"]
        widgets = {
            "doc_no": forms.NumberInput(attrs={"min": "1"}),
            "entry_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "remarks": forms.TextInput(attrs={"maxlength": "200", "placeholder": "Entry remarks"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["doc_no"].required = False
        self.fields["remarks"].required = False
        if not self.instance.pk and not self.initial.get("doc_no"):
            self.fields["doc_no"].initial = ProductionEntry.next_doc_no()
        if not self.instance.pk and not self.initial.get("entry_date"):
            self.fields["entry_date"].initial = timezone.localdate()


ProductionEntryLineFormSet = inlineformset_factory(
    ProductionEntry, ProductionEntryLine,
    form=ProductionEntryLineForm,
    extra=0, can_delete=True,
)


class CompanyProfileForm(forms.ModelForm):
    class Meta:
        model = CompanyProfile
        fields = [
            "name", "legal_name", "gstin", "address", "address_line1", "address_line2",
            "city", "pin", "phone", "email", "state_code", "bank_details",
            "fy_start_month", "bill_number_digits", "bill_number_start",
            "low_stock_threshold",
            "salary_p1_start_day", "salary_p1_end_day", "salary_p1_due_day",
            "salary_p2_start_day", "salary_p2_end_day", "salary_p2_due_day",
            "salary_p1_share_percent",
            "electricity_reminder_days", "salary_reminder_days",
            "cash_opening_balance", "cash_opening_date",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "bank_details": forms.Textarea(attrs={"rows": 2}),
            "pin": forms.TextInput(attrs={"inputmode": "numeric", "maxlength": 6}),
            "cash_opening_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }

    def clean_pin(self):
        pin = (self.cleaned_data.get("pin") or "").strip()
        if pin and (len(pin) != 6 or not pin.isdigit()):
            raise forms.ValidationError("PIN code must be 6 digits.")
        return pin


class UserManageForm(forms.Form):
    """Create / edit staff users and tick feature / report / notification grants."""

    username = forms.CharField(max_length=150)
    password = forms.CharField(
        max_length=128, required=False, widget=forms.PasswordInput,
        help_text="Leave blank when editing to keep the current password.",
    )
    first_name = forms.CharField(max_length=150, required=False)
    is_active = forms.BooleanField(required=False, initial=True)
    access = forms.MultipleChoiceField(required=False)

    def __init__(self, *args, user=None, **kwargs):
        from .access import CATALOG
        from .models import UserAccess

        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["access"].choices = [(item.key, item.label) for item in CATALOG]
        if user is not None:
            self.fields["username"].initial = user.username
            self.fields["first_name"].initial = user.first_name
            self.fields["is_active"].initial = user.is_active
            if user.is_superuser:
                initial_keys = [item.key for item in CATALOG]
            else:
                profile = UserAccess.objects.filter(user=user).first()
                initial_keys = list(profile.keys) if profile else []
            self.fields["access"].initial = initial_keys
            self.fields["password"].required = False
        else:
            self.fields["password"].required = True
            self.fields["password"].help_text = ""

    def clean_username(self):
        from django.contrib.auth.models import User

        username = self.cleaned_data["username"].strip()
        qs = User.objects.filter(username=username)
        if self.user is not None:
            qs = qs.exclude(pk=self.user.pk)
        if qs.exists():
            raise forms.ValidationError("That username is already taken.")
        return username

    def clean_access(self):
        from .access import ALL_KEYS

        return [key for key in self.cleaned_data.get("access") or [] if key in ALL_KEYS]

    def save(self):
        from django.contrib.auth.models import User

        from .models import UserAccess

        data = self.cleaned_data
        if self.user is None:
            user = User.objects.create_user(
                username=data["username"],
                password=data["password"],
                first_name=data.get("first_name") or "",
            )
        else:
            user = self.user
            user.username = data["username"]
            user.first_name = data.get("first_name") or ""
            if data.get("password"):
                user.set_password(data["password"])
        user.is_active = bool(data.get("is_active"))
        user.save()
        UserAccess.objects.update_or_create(
            user=user, defaults={"keys": data.get("access") or []},
        )
        if hasattr(user, "_access_keys"):
            del user._access_keys
        return user


class PackingMaterialForm(forms.ModelForm):
    class Meta:
        model = PackingMaterial
        fields = ["code", "name", "short_label", "sort_order", "is_active"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.fields["code"].widget.attrs["readonly"] = True
            self.fields["code"].help_text = "Code cannot change after create."

    def clean_code(self):
        if self.instance.pk:
            return self.instance.code
        code = (self.cleaned_data.get("code") or "").strip().lower()
        if not code:
            raise forms.ValidationError("Code is required.")
        return code


class EmptyReturnForm(forms.ModelForm):
    class Meta:
        model = EmptyReturn
        fields = ["party", "return_date", "notes"]
        widgets = {
            "return_date": forms.DateInput(attrs={"type": "date"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["party"].queryset = Party.objects.filter(
            party_type__in=[Party.Type.CUSTOMER, Party.Type.BOTH], is_active=True,
        ).order_by("name")
        self.fields["party"].empty_label = "— select customer —"


class EmptyReturnLineForm(forms.ModelForm):
    class Meta:
        model = EmptyReturnLine
        fields = ["packaging_type", "qty", "actual_weight_kg"]
        widgets = {
            "qty": forms.NumberInput(attrs={"step": "0.001", "min": "0.001"}),
            "actual_weight_kg": forms.NumberInput(attrs={"step": "0.001", "min": "0"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        PackingMaterial.ensure_defaults()
        self.fields["packaging_type"].queryset = PackingMaterial.choosable()
        self.fields["packaging_type"].empty_label = "— packing type —"
        self.fields["actual_weight_kg"].required = False


EmptyReturnLineFormSet = inlineformset_factory(
    EmptyReturn, EmptyReturnLine,
    form=EmptyReturnLineForm,
    extra=1,
    can_delete=True,
)
