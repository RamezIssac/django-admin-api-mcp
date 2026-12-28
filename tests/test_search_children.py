"""Multi-table children with their own admin: found through the parent's target, stored once, kept current."""

from io import StringIO

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.db import models
from django.test.utils import isolate_apps

from admin_api_mcp import AdminApiSite
from admin_api_mcp.contrib.search.backend import SearchEntityBackend
from admin_api_mcp.contrib.search.indexer import Indexer, set_indexer, shares_pk
from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.mcp.resolve import LiveEntityBackend, allowed_targets
from tests.search_site import PartyAdmin, picks
from tests.testapp.models import Order, Party, PartyProxy, Vendor, Wholesaler

ENGINES = {
    "db": {"BACKEND": "admin_api_mcp.contrib.search.engines.db.DatabaseEngine"},
    "memory": {"BACKEND": "tests.test_search_engines.MemoryEngine"},  # no scope pushdown: the core post-filters
}


class OwnPartyAdmin(PartyAdmin):
    def get_queryset(self, request):
        return super().get_queryset(request).exclude(name__startswith="Private")


class VendorAdmin(admin.ModelAdmin):
    search_fields = ["name", "city"]

    def get_queryset(self, request):
        return super().get_queryset(request).exclude(name__contains="Hidden")


class WholesalerAdmin(admin.ModelAdmin):
    search_fields = ["region"]  # the parents' fields come from their own admins


def family_site(name, *extra):
    """Party, Vendor and Order, plus ``extra`` (model, admin) pairs, on an MCP site of their own."""
    site = admin.AdminSite(name=name)
    site.register(Party, OwnPartyAdmin)
    site.register(Vendor, VendorAdmin)
    site.register(Order, admin.ModelAdmin)
    for model, model_admin in extra:
        site.register(model, model_admin)
    return AdminMcpSite(AdminApiSite(site, name=f"{name}_api"), name=f"{name}_mcp")


family_mcp = family_site("search_family")
grandchild_mcp = family_site("search_family_grandchild", (Wholesaler, WholesalerAdmin))
FOR_PARTY = {"model": "testapp.order", "field": "party"}


@pytest.fixture(params=list(ENGINES))
def family(request, settings, indexer):
    """The family site's indexer on each engine."""
    settings.ADMIN_API_SEARCH = {"DEFAULT_ENGINE": request.param, "ENGINES": ENGINES}
    family_indexer = Indexer(sites=[family_mcp])
    set_indexer(family_indexer)
    return family_indexer


@pytest.fixture
def grandchild(indexer):
    """The site where the grandchild Wholesaler has its own admin too."""
    grandchild_indexer = Indexer(sites=[grandchild_mcp])
    set_indexer(grandchild_indexer)
    return grandchild_indexer


def stored(*models) -> list:
    """``(model, pk, field, norm)`` of every object row of the db engine."""
    from admin_api_mcp.contrib.search.models import SearchEntry

    entries = SearchEntry.objects.filter(kind="object").select_related("content_type")
    return sorted((e.content_type.model, e.object_pk, e.field, e.norm) for e in entries)


def rebuild():
    call_command("rebuild_search_index", verbosity=0, stdout=StringIO())


def user_with(*codenames):
    user = get_user_model().objects.create_user("_".join(codenames), "u@x.io", "pw", is_staff=True)
    user.user_permissions.add(*Permission.objects.filter(codename__in=codenames))
    return user


@pytest.mark.parametrize("refresh", ["signals", "rebuild"])
def test_for_field_on_the_parent_finds_a_child(search_resolve, family, indexed, refresh):
    """The field points to Party, Vendor has its own admin: the vendor comes back once, as a party."""
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies", city="Cairo")
        party = Party.objects.create(name="Nile Bank")
    if refresh == "rebuild":
        rebuild()
    out = search_resolve({"text": "nile", "for_field": FOR_PARTY}, site=family_mcp)
    assert sorted(picks(out["objects"], "model", "id", "label")) == [
        ("testapp.party", vendor.pk, "Nile Supplies"),
        ("testapp.party", party.pk, "Nile Bank"),
    ]
    out = search_resolve({"text": "nile supplies", "for_field": FOR_PARTY}, site=family_mcp)
    assert out["objects"]["status"] == "unique"


def test_a_search_on_the_child_keeps_its_result(search_resolve, family, indexed):
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies", city="Cairo")
        Party.objects.create(name="Nile Bank")
    out = search_resolve({"text": "nile", "models": ["testapp.vendor"]}, site=family_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.vendor", vendor.pk)]
    out = search_resolve({"text": "cairo", "models": ["testapp.vendor"]}, site=family_mcp)
    assert picks(out["objects"], "id", "matched_field") == [(vendor.pk, "city")]
    out = search_resolve({"text": "cairo", "models": ["testapp.party"]}, site=family_mcp)
    assert out["objects"]["status"] == "none"  # city is the vendor admin's field, not the party admin's


def test_an_unscoped_search_names_the_nearest_model_once(search_resolve, family, indexed):
    """With both admins searched, the vendor is one vendor candidate, not a vendor and a party."""
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies")
        party = Party.objects.create(name="Nile Bank")
    out = search_resolve({"text": "nile", "kind": "objects"}, site=family_mcp)
    assert sorted(picks(out["objects"], "model", "id")) == [("testapp.party", party.pk), ("testapp.vendor", vendor.pk)]
    out = search_resolve({"text": "nile supplies", "kind": "objects"}, site=family_mcp)
    assert out["objects"]["status"] == "unique"


def test_rows_are_stored_once_under_the_child(search_resolve, indexer, indexed, django_capture_on_commit_callbacks):
    """A save through the parent class and a rebuild both write the vendor's rows under Vendor only."""
    set_indexer(Indexer(sites=[family_mcp]))
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies", city="Cairo")
        other = Vendor.objects.create(name="Nile Traders")
    expected = [
        ("vendor", str(vendor.pk), "city", "cairo"),
        ("vendor", str(vendor.pk), "name", "nile supplies"),
        ("vendor", str(other.pk), "name", "nile traders"),
    ]
    assert stored() == expected
    with indexed():
        as_party = Party.objects.get(pk=vendor.pk)
        as_party.name = "Nile Supply Co"
        as_party.save()
    expected[1] = ("vendor", str(vendor.pk), "name", "nile supply co")
    assert stored() == expected
    rebuild()
    assert stored() == expected
    out = search_resolve({"text": "nile", "for_field": FOR_PARTY}, site=family_mcp, limit=1)
    assert out["objects"]["status"] == "ambiguous" and out["objects"]["more"] is True


def test_the_child_rows_hold_the_parent_admins_fields(search_resolve, grandchild, indexed):
    """Wholesaler's admin searches only region; its rows also hold Vendor's and Party's fields."""
    assert grandchild.index_fields(Wholesaler) == ("region", "name", "city", "code")
    assert grandchild.index_fields(Vendor) == ("name", "city", "code")
    with indexed():
        wholesaler = Wholesaler.objects.create(name="Delta Wholesale", code="W-1", city="Tanta", region="Delta")
    out = search_resolve({"text": "w-1", "for_field": FOR_PARTY}, site=grandchild_mcp)
    assert picks(out["objects"], "model", "id", "matched_field") == [("testapp.party", wholesaler.pk, "code")]
    out = search_resolve({"text": "tanta", "models": ["testapp.vendor"]}, site=grandchild_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.vendor", wholesaler.pk)]
    out = search_resolve({"text": "delta", "models": ["testapp.wholesaler"]}, site=grandchild_mcp)
    assert picks(out["objects"], "matched_field") == [("region",)]  # its own admin's field only


# --- rights -----------------------------------------------------------------------------------
def test_a_user_who_sees_the_parent_only(search_resolve, family, indexed):
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies")
        hidden = Vendor.objects.create(name="Hidden Nile Vendor")  # the vendor admin hides it, the party admin shows it
    user = user_with("view_order", "view_party")
    out = search_resolve({"text": "nile", "for_field": FOR_PARTY}, site=family_mcp, user=user)
    assert sorted(picks(out["objects"], "model", "id")) == [("testapp.party", vendor.pk), ("testapp.party", hidden.pk)]
    out = search_resolve({"text": "nile", "kind": "objects"}, site=family_mcp, user=user)
    assert sorted(picks(out["objects"], "model", "id")) == [("testapp.party", vendor.pk), ("testapp.party", hidden.pk)]


def test_a_user_who_sees_the_child_only(search_resolve, family, indexed):
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies")
        Vendor.objects.create(name="Hidden Nile Vendor")
        Party.objects.create(name="Nile Bank")
    user = user_with("view_order", "view_vendor")
    out = search_resolve({"text": "nile", "for_field": FOR_PARTY}, site=family_mcp, user=user)
    assert out["error"] == "not_found"
    out = search_resolve({"text": "nile", "kind": "objects"}, site=family_mcp, user=user)
    assert picks(out["objects"], "model", "id") == [("testapp.vendor", vendor.pk)]


def test_the_parent_admins_queryset_decides_through_the_parent(search_resolve, family, indexed):
    with indexed():
        private = Vendor.objects.create(name="Private Nile Vendor")  # the party admin hides it
    out = search_resolve({"text": "nile", "for_field": FOR_PARTY}, site=family_mcp)
    assert out["objects"]["status"] == "none"
    out = search_resolve({"text": "nile", "models": ["testapp.vendor"]}, site=family_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.vendor", private.pk)]


# --- refresh ----------------------------------------------------------------------------------
def test_create_change_and_delete_keep_the_rows_current(search_resolve, grandchild, indexed):
    """Signals on a plain party, a vendor and a wholesaler with its own admin, then a rebuild that agrees."""
    with indexed():
        party = Party.objects.create(name="Plain Party")
        vendor = Vendor.objects.create(name="Some Vendor", city="Giza")
        wholesaler = Wholesaler.objects.create(name="Some Wholesaler", region="Delta")
    p, v, w = str(party.pk), str(vendor.pk), str(wholesaler.pk)
    created = [
        ("party", p, "name", "plain party"),
        ("vendor", v, "city", "giza"),
        ("vendor", v, "name", "some vendor"),
        ("wholesaler", w, "name", "some wholesaler"),
        ("wholesaler", w, "region", "delta"),
    ]
    assert stored() == created
    with indexed():
        party.name, vendor.city, wholesaler.region = "Plain Party Co", "Luxor", "Sinai"
        party.save()
        vendor.save()
        wholesaler.save()
    changed = [
        ("party", p, "name", "plain party co"),
        ("vendor", v, "city", "luxor"),
        ("vendor", v, "name", "some vendor"),
        ("wholesaler", w, "name", "some wholesaler"),
        ("wholesaler", w, "region", "sinai"),
    ]
    assert stored() == changed
    with indexed():  # through the parent class: the deepest child, Wholesaler, holds the row
        as_party = Party.objects.get(pk=wholesaler.pk)
        as_party.save()
    assert stored() == changed
    rebuild()
    assert stored() == changed
    out = search_resolve({"text": "some", "for_field": FOR_PARTY}, site=grandchild_mcp)
    assert sorted(picks(out["objects"], "id")) == [(vendor.pk,), (wholesaler.pk,)]
    with indexed():
        party.delete()
        vendor.delete()
        Party.objects.get(pk=wholesaler.pk).delete()  # through the parent: the cascade reaches the grandchild
    assert stored() == []


def test_a_grandchild_without_an_admin_belongs_to_its_nearest_admin(search_resolve, family, indexed):
    with indexed():
        wholesaler = Wholesaler.objects.create(name="Delta Wholesale", city="Tanta", region="Delta")
    if family.engine.name == "db":
        assert stored() == [
            ("vendor", str(wholesaler.pk), "city", "tanta"),
            ("vendor", str(wholesaler.pk), "name", "delta wholesale"),
        ]
    out = search_resolve({"text": "delta", "for_field": FOR_PARTY}, site=family_mcp)
    assert picks(out["objects"], "model", "id") == [("testapp.party", wholesaler.pk)]
    with indexed():
        wholesaler.delete()
    assert search_resolve({"text": "delta", "for_field": FOR_PARTY}, site=family_mcp)["objects"]["status"] == "none"


def test_a_polymorphic_parent_instance_is_indexed_as_its_child(indexer):
    """A parent instance whose django-polymorphic type is a child with its own admin reads the child's fields."""
    vendor = Vendor.objects.create(name="Zed Vendor", city="Aswan")
    party = Party.objects.get(pk=vendor.pk)
    party.polymorphic_ctype_id = ContentType.objects.get_for_model(Vendor).pk
    family_indexer = Indexer(sites=[family_mcp])
    family_indexer.index_object(party)
    assert stored() == [("vendor", str(vendor.pk), "city", "aswan"), ("vendor", str(vendor.pk), "name", "zed vendor")]


def test_the_parent_fingerprint_names_its_indexed_children(indexer):
    """Adding or removing a child admin changes which rows the parent's rebuild writes."""
    parties = admin.AdminSite(name="search_parties")
    parties.register(Party, OwnPartyAdmin)
    alone = AdminMcpSite(AdminApiSite(parties, name="search_parties_api"), name="search_parties_mcp")
    found = {Indexer(sites=[site]).fingerprint(Party) for site in (alone, family_mcp, grandchild_mcp)}
    assert len(found) == 3


class CodeOnlyAdmin(admin.ModelAdmin):
    search_fields = ["code"]


def test_a_proxy_with_its_own_admin_keeps_its_own_rows(indexer, rf, superuser):
    """A registered proxy is a copy: out of the parent's scope, and its rows hold only its admin's fields.
    A proxy without an admin stays in the parent's scope."""
    site = family_site("search_family_proxy", (PartyProxy, CodeOnlyAdmin))
    assert Indexer(sites=[site]).index_fields(PartyProxy) == ("code",)
    request = rf.post("/mcp/")
    request.user = superuser

    def party_scope(mcp_site):
        target = allowed_targets(mcp_site, request)["testapp.party"]
        by_ct = SearchEntityBackend(mcp_site)._scopes([target])
        return {ContentType.objects.get_for_id(pk).model for pk in by_ct}

    assert party_scope(site) == {"party", "vendor", "wholesaler"}
    assert party_scope(family_mcp) == {"party", "partyproxy", "vendor", "wholesaler"}


@isolate_apps("tests.testapp")
def test_a_child_with_its_own_pk_does_not_share_the_parents():
    """A parent link beside a pk of its own: the child's object_pk is not the parent's pk."""

    class OwnPkVendor(Party):
        own_id = models.AutoField(primary_key=True)
        party_link = models.OneToOneField(Party, models.CASCADE, parent_link=True, related_name="+")

        class Meta:
            app_label = "testapp"

    assert shares_pk(Wholesaler, Party) and not shares_pk(OwnPkVendor, Party)


# --- the live backend agrees on the asked model ------------------------------------------------
def test_the_live_backend_gives_the_same_candidates(search_resolve, family, indexed):
    class Live(AdminMcpSite):
        entity_backend_class = LiveEntityBackend

    live_mcp = Live(family_mcp.api_site, name="search_family_live")
    with indexed():
        Vendor.objects.create(name="Nile Supplies")
        Party.objects.create(name="Nile Bank")
        Vendor.objects.create(name="Nile Hidden Vendor")  # the party admin's ^name needs the term first
    for term in ({"text": "nile", "for_field": FOR_PARTY}, {"text": "nile", "models": ["testapp.vendor"]}):
        found = picks(search_resolve(term, site=family_mcp)["objects"], "model", "id", "label")
        assert sorted(found) == sorted(picks(search_resolve(term, site=live_mcp)["objects"], "model", "id", "label"))
