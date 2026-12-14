from decimal import Decimal

from django import forms
from django.utils import timezone

from core.models import Product

from .models import (
    STAGE_CHOICES, STAGES, CostSetting, Downtime, Machine, ProductionRun, ScrapReason, Worker,
    stage_product_stage,
)


class MachineForm(forms.ModelForm):
    class Meta:
        model = Machine
        fields = ["code", "name", "stage", "notes", "is_active"]


class WorkerForm(forms.ModelForm):
    class Meta:
        model = Worker
        fields = ["name", "phone", "is_active"]


class ScrapReasonForm(forms.ModelForm):
    class Meta:
        model = ScrapReason
        fields = ["name", "is_active"]


class RunForm(forms.ModelForm):
    """One screen for every stage. The stage picks which products and machines are offered."""

    stage = forms.ChoiceField(choices=STAGE_CHOICES)

    class Meta:
        model = ProductionRun
        fields = [
            "stage", "product", "machine", "work_date", "shift", "operator", "helper",
            "qty_out", "scrap_qty", "scrap_reason", "remarks",
        ]
        widgets = {"work_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")}

    def __init__(self, *args, stage=None, **kwargs):
        super().__init__(*args, **kwargs)
        chosen = (
            (self.data.get("stage") if self.is_bound else None)
            or (self.instance.stage if self.instance.pk else None)
            or stage
        )
        self.stage = chosen if chosen in STAGES else "compound"
        self.fields["stage"].initial = self.stage
        if self.instance.pk:
            self.fields["stage"].disabled = True
        self.fields["product"].queryset = (
            Product.objects.for_picker(stage=stage_product_stage(self.stage))
            .filter(is_active=True).select_related("unit").order_by("name")
        )
        self.fields["product"].label_from_instance = lambda p: f"{p.name} ({p.code})"
        self.fields["machine"].queryset = Machine.objects.filter(stage=self.stage, is_active=True)
        self.fields["operator"].queryset = Worker.objects.filter(is_active=True)
        self.fields["helper"].queryset = Worker.objects.filter(is_active=True)
        self.fields["helper"].empty_label = "None"
        self.fields["scrap_reason"].queryset = ScrapReason.objects.filter(is_active=True)
        self.fields["scrap_reason"].empty_label = "None"
        for name in ("qty_out", "scrap_qty"):
            self.fields[name].widget.attrs.update({"inputmode": "decimal", "step": "0.001", "min": "0"})
        if not self.is_bound and not self.instance.pk:
            self.fields["work_date"].initial = timezone.localdate()

    def clean_scrap_qty(self):
        return self.cleaned_data.get("scrap_qty") or Decimal("0")

    def clean(self):
        data = super().clean()
        stage = data.get("stage") or self.stage
        product, machine = data.get("product"), data.get("machine")
        if product and product.stage != stage_product_stage(stage):
            self.add_error("product", f"{STAGES[stage][0]} makes {stage_product_stage(stage)} products only.")
        if machine and machine.stage != stage:
            self.add_error("machine", "That machine is not on this stage.")
        return data


class InputLineForm(forms.Form):
    product = forms.ModelChoiceField(queryset=Product.objects.filter(is_active=True))
    qty = forms.DecimalField(max_digits=14, decimal_places=3, min_value=Decimal("0.001"))


InputFormSet = forms.formset_factory(InputLineForm, extra=0, can_delete=True)


class DowntimeForm(forms.ModelForm):
    class Meta:
        model = Downtime
        fields = ["machine", "reason", "started_at", "ended_at", "operator", "note"]
        widgets = {
            "started_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
            "ended_at": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["started_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"]
        self.fields["ended_at"].input_formats = ["%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"]
        self.fields["machine"].queryset = Machine.objects.filter(is_active=True)
        self.fields["operator"].queryset = Worker.objects.filter(is_active=True)
        if not self.is_bound and not self.instance.pk:
            self.fields["started_at"].initial = timezone.localtime().replace(second=0, microsecond=0)

    def clean(self):
        data = super().clean()
        s, e = data.get("started_at"), data.get("ended_at")
        if s and e and e < s:
            self.add_error("ended_at", "End cannot be before the start.")
        return data


class CostSettingsForm(forms.Form):
    """One conversion-cost field per stage (Rs per kg made)."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        CostSetting.ensure_defaults()
        self.settings = {c.stage: c for c in CostSetting.objects.all()}
        for key, (label, *_rest) in STAGES.items():
            self.fields[f"conv_{key}"] = forms.DecimalField(
                label=f"{label} — conversion Rs/kg", min_value=Decimal("0"), max_digits=10,
                decimal_places=2, initial=self.settings[key].conversion_per_kg,
                widget=forms.NumberInput(attrs={"step": "0.01", "min": "0"}),
            )

    def save(self):
        for key, obj in self.settings.items():
            obj.conversion_per_kg = self.cleaned_data[f"conv_{key}"]
            obj.save(update_fields=["conversion_per_kg"])
