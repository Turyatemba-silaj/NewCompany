from django import forms
from .models import Organization, Branch, Department


class EnterpriseModelForm(forms.ModelForm):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        for field in self.fields.values():
            if isinstance(field.widget, forms.CheckboxInput):
                css = "form-check-input"
            elif isinstance(field.widget, forms.Select):
                css = "form-select"
            else:
                css = "form-control"

            field.widget.attrs["class"] = css


class OrganizationForm(EnterpriseModelForm):

    class Meta:
        model = Organization
        fields = [
            "name",
            "code",
            "registration_number",
            "email",
            "phone",
            "address",
            "logo",
            "is_active",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
        }


class BranchForm(EnterpriseModelForm):

    class Meta:
        model = Branch
        fields = [
            "organization",
            "region",
            "name",
            "code",
            "address",
            "email",
            "phone",
            "is_headquarters",
            "is_active",
        ]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 3}),
        }


class DepartmentForm(EnterpriseModelForm):

    class Meta:
        model = Department
        fields = [
            "organization",
            "name",
            "code",
            "description",
            "is_active",
        ]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

from django.utils import timezone
from webroaster.models import Employee


class EmployeeAssignmentForm(forms.Form):

    employee = forms.ModelChoiceField(
        queryset=Employee.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )

    branch = forms.ModelChoiceField(
        queryset=Branch.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )

    department = forms.ModelChoiceField(
        queryset=Department.objects.none(),
        widget=forms.Select(attrs={"class": "form-select"})
    )

    effective_date = forms.DateField(
        initial=timezone.localdate,
        widget=forms.DateInput(
            attrs={
                "class": "form-control",
                "type": "date",
            }
        )
    )

    reason = forms.CharField(
        label="Assignment or transfer reason",
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
            }
        )
    )

    def __init__(self, *args, **kwargs):

        super().__init__(*args, **kwargs)

        self.fields["employee"].queryset = (
            Employee.objects.order_by(
                "first_name", "last_name"
            )
        )

        self.fields["branch"].queryset = (
            Branch.objects.filter(
                is_active=True,
                organization__is_active=True
            ).order_by("name")
        )

        self.fields["department"].queryset = (
            Department.objects.filter(
                is_active=True,
                organization__is_active=True
            ).order_by("name")
        )

    def clean(self):

        cleaned = super().clean()

        branch = cleaned.get("branch")
        department = cleaned.get("department")

        if branch and department:

            if branch.organization_id != department.organization_id:
                raise forms.ValidationError(
                    "Branch and department must belong "
                    "to the same organization."
                )

        return cleaned

