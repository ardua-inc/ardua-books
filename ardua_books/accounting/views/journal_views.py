"""
General Ledger / Journal Entry views.
"""

from django.contrib import messages
from django.core.paginator import Paginator
from django.contrib.auth.mixins import LoginRequiredMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import ListView, DetailView, TemplateView

from accounting.forms import ManualJournalEntryForm, ManualJournalLineFormSet, ReverseEntryForm
from accounting.models import JournalEntry, JournalLine
from accounting.report_period import JOURNAL_ENTRIES_DEFAULT, period_context, resolve_report_period
from accounting.services.journal import JournalEntryService
from accounting.views.mixins import FilterPersistenceMixin, ReadOnlyUserMixin


class JournalEntryListView(LoginRequiredMixin, FilterPersistenceMixin, TemplateView):
    template_name = "accounting/journal_entry_list.html"

    # Filter persistence
    filter_persistence_key = "journal_list_filters"
    filter_params = ["date_preset", "date_from", "date_to", "per_page"]

    DEFAULT_PAGE_SIZE = 25
    PAGE_SIZE_OPTIONS = [10, 25, 50, 100]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        period = resolve_report_period(self.request.GET, default=JOURNAL_ENTRIES_DEFAULT)
        from_date, to_date = period.from_date, period.to_date

        qs = JournalEntry.objects.order_by("-posted_at", "-id")

        # Apply date filters
        if from_date:
            qs = qs.filter(posted_at__date__gte=from_date)
        if to_date:
            qs = qs.filter(posted_at__date__lte=to_date)

        # Pagination
        page_size = self.request.GET.get("per_page", self.DEFAULT_PAGE_SIZE)
        try:
            page_size = int(page_size)
            if page_size not in self.PAGE_SIZE_OPTIONS:
                page_size = self.DEFAULT_PAGE_SIZE
        except (ValueError, TypeError):
            page_size = self.DEFAULT_PAGE_SIZE

        paginator = Paginator(qs, page_size)
        page_number = self.request.GET.get("page", 1)
        page_obj = paginator.get_page(page_number)

        ctx.update({
            "entries": page_obj,
            "page_obj": page_obj,
            "paginator": paginator,
            **period_context(period),
            "per_page": page_size,
            "page_size_options": self.PAGE_SIZE_OPTIONS,
        })
        return ctx


class JournalEntryDetailView(LoginRequiredMixin, DetailView):
    model = JournalEntry
    template_name = "accounting/journal_entry_detail.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        entry = self.object

        context["lines"] = JournalLine.objects.filter(entry=entry).select_related("account")

        if entry.source_object:
            context["source_object"] = entry.source_object

        context["reverses"] = entry.reverses
        context["reversed_by"] = entry.reversed_by
        context["can_reverse"] = entry.is_manual and not context["reverses"] and not context["reversed_by"]
        if context["can_reverse"]:
            context["reverse_form"] = ReverseEntryForm()
        return context


class ManualJournalEntryCreateView(LoginRequiredMixin, ReadOnlyUserMixin, View):
    """Enter a balanced journal entry by hand (JournalEntryService.create_manual_entry)."""
    template_name = "accounting/journal_entry_form.html"

    def get(self, request):
        return render(request, self.template_name, {
            "form": ManualJournalEntryForm(),
            "formset": ManualJournalLineFormSet(prefix="lines"),
        })

    def post(self, request):
        form = ManualJournalEntryForm(request.POST)
        formset = ManualJournalLineFormSet(request.POST, prefix="lines")
        context = {"form": form, "formset": formset}
        if not (form.is_valid() and formset.is_valid()):
            return render(request, self.template_name, context)
        try:
            je = JournalEntryService.create_manual_entry(
                form.cleaned_data["date"], form.cleaned_data["memo"], formset.lines(), user=request.user,
            )
        except ValueError as e:
            context["entry_error"] = str(e)
            return render(request, self.template_name, context)
        messages.success(request, f"Journal entry #{je.id} posted.")
        return redirect("accounting:journal_detail", pk=je.id)


class JournalEntryReverseView(LoginRequiredMixin, ReadOnlyUserMixin, View):
    """Post the reversal of a manual entry (from its detail page)."""

    def post(self, request, pk):
        je = get_object_or_404(JournalEntry, pk=pk)
        form = ReverseEntryForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Enter a valid reversal date.")
            return redirect("accounting:journal_detail", pk=je.id)
        try:
            reversal = JournalEntryService.reverse_entry(je, form.cleaned_data["date"], user=request.user)
        except ValueError as e:
            messages.error(request, f"Could not reverse: {e}")
            return redirect("accounting:journal_detail", pk=je.id)
        messages.success(request, f"JE #{je.id} reversed by JE #{reversal.id}.")
        return redirect("accounting:journal_detail", pk=reversal.id)
