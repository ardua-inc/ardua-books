"""
Viewer-group (read-only) access to the TransactionRule views.

TransactionRuleListView was the one rule view without ReadOnlyUserMixin. Its
siblings (create, edit, delete) let a Viewer read but answer any mutating
request with 403. These tests pin the same behaviour on all four, so a view
added or edited later cannot silently drop the guard.
"""

import pytest
from django.contrib.auth.models import Group
from django.urls import reverse

from accounting.models import TransactionRule
from accounting.views import bank_views
from accounting.views.mixins import ReadOnlyUserMixin
from conftest import TransactionRuleFactory, UserFactory

RULE_VIEWS = [
    bank_views.TransactionRuleListView,
    bank_views.TransactionRuleCreateView,
    bank_views.TransactionRuleUpdateView,
    bank_views.TransactionRuleDeleteView,
]


@pytest.fixture
def viewer(client, db):
    user = UserFactory()
    user.groups.add(Group.objects.get_or_create(name="Viewer")[0])
    client.force_login(user)
    return client


@pytest.fixture
def editor(client, db):
    client.force_login(UserFactory())
    return client


@pytest.fixture
def rule(db):
    return TransactionRuleFactory(name="AWS", description_contains="AWS")


@pytest.mark.parametrize("view", RULE_VIEWS, ids=lambda v: v.__name__)
def test_every_rule_view_carries_the_read_only_guard(view):
    assert issubclass(view, ReadOnlyUserMixin)


def test_viewer_can_read_the_rule_list(viewer, rule):
    response = viewer.get(reverse("accounting:transactionrule_list"))
    assert response.status_code == 200
    assert rule in response.context["rules"]


def test_viewer_post_to_the_rule_list_is_forbidden(viewer, rule):
    """The guard answers 403 before ListView's own 405 for an unsupported method."""
    response = viewer.post(reverse("accounting:transactionrule_list"))
    assert response.status_code == 403


def test_non_viewer_post_to_the_rule_list_is_only_method_not_allowed(editor, rule):
    """Control for the test above: without the Viewer group the same POST
    reaches ListView and gets 405, so the 403 really comes from the guard."""
    response = editor.post(reverse("accounting:transactionrule_list"))
    assert response.status_code == 405


def test_viewer_cannot_create_a_rule(viewer, rule):
    response = viewer.post(
        reverse("accounting:transactionrule_create"),
        {
            "name": "Sneaky",
            "description_contains": "SNEAKY",
            "category": rule.category.pk,
            "priority": 0,
            "is_active": "on",
        },
    )
    assert response.status_code == 403
    assert not TransactionRule.objects.filter(name="Sneaky").exists()


def test_viewer_cannot_edit_a_rule(viewer, rule):
    response = viewer.post(
        reverse("accounting:transactionrule_edit", args=[rule.pk]),
        {
            "name": "Renamed",
            "description_contains": "AWS",
            "category": rule.category.pk,
            "priority": 0,
            "is_active": "on",
        },
    )
    assert response.status_code == 403
    rule.refresh_from_db()
    assert rule.name == "AWS"


def test_viewer_cannot_delete_a_rule(viewer, rule):
    response = viewer.post(reverse("accounting:transactionrule_delete", args=[rule.pk]))
    assert response.status_code == 403
    assert TransactionRule.objects.filter(pk=rule.pk).exists()


def test_viewer_can_open_the_edit_form(viewer, rule):
    """Read-only means GET still works on the form views, as on every other guarded view."""
    response = viewer.get(reverse("accounting:transactionrule_edit", args=[rule.pk]))
    assert response.status_code == 200
