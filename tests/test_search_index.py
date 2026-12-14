"""The search index rows: field derivation, post_save, post_delete, label rows, rebuild and ensure."""

import json
from io import StringIO

import pytest
from django.apps import apps as django_apps
from django.contrib import admin
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.management import CommandError, call_command
from django.db import models
from django.db.models.functions import Lower
from django.db.models.signals import post_migrate
from django.test import RequestFactory, override_settings
from django.test.utils import isolate_apps, register_lookup

from admin_api_mcp import AdminApiSite
from admin_api_mcp.contrib.search.backend import SearchEntityBackend
from admin_api_mcp.contrib.search.indexer import (
    Indexer,
    _index_saved,
    _unindex_deleted,
    content_type_of,
    get_indexer,
    indexing_suspended,
    local_field_name,
    on_post_migrate,
    set_indexer,
)
from admin_api_mcp.contrib.search.models import SearchEntry, SearchIndexState
from admin_api_mcp.mcp import AdminMcpSite
from tests.search_site import PartyAdmin, mcp_site
from tests.testapp import admin as testadmin
from tests.testapp.models import Client, Party, Payment, Sales, Tag, Vendor
from tests.urls import mcp_site as testapp_mcp_site


def rows(model=None, kind="object"):
    entries = SearchEntry.objects.filter(kind=kind)
    if model is not None:
        entries = entries.filter(content_type=ContentType.objects.get_for_model(model, for_concrete_model=False))
    return sorted(entries.values_list("object_pk", "field", "norm"))


def test_indexed_models_follow_mcp_exposure_and_exclusions(indexer):
    labels = sorted(m._meta.label_lower for m in indexer.admins)
    # Tag is hidden from MCP, the user model is excluded, the API token admin is excluded
    assert labels == ["testapp.client", "testapp.party", "testapp.payment", "testapp.sales"]


def test_index_fields(indexer):
    assert indexer.index_fields(Client) == ("name",)
    assert indexer.index_fields(Sales) == ("slug",)  # client__name is a relation path
    assert indexer.index_fields(Party) == ("name", "code")  # booleans and dates are skipped
    assert indexer.index_fields(Vendor) == ()


@pytest.mark.parametrize(
    "search_field, expected",
    [
        ("^name", "name"),
        ("=code", "code"),
        ("name__iexact", "name"),
        ("name__nope", None),
        ("client__name", None),
        ("pk", "id"),
    ],
)
def test_local_field_name(search_field, expected):
    model = Party if search_field != "client__name" else Sales
    assert local_field_name(model, search_field) == expected


def test_get_search_index_fields_replaces_the_default(indexer, monkeypatch):
    monkeypatch.setattr(PartyAdmin, "get_search_index_fields", lambda self: ["code"], raising=False)
    assert Indexer(sites=[mcp_site]).index_fields(Party) == ("code",)


def test_post_save_writes_rows_on_commit(indexed):
    Client.objects.create(name="Not yet")
    assert rows(Client) == []  # no commit, no rows
    with indexed():
        alpha = Client.objects.create(name="Ålpha  Trading")
        party = Party.objects.create(name="Acme", code="AC-1")
    assert rows(Client) == [(str(alpha.pk), "name", "alpha trading")]
    assert rows(Party) == [(str(party.pk), "code", "ac-1"), (str(party.pk), "name", "acme")]


def test_save_updates_and_drops_empty_fields(indexed):
    with indexed():
        party = Party.objects.create(name="Acme", code="AC-1")
    before = SearchEntry.objects.get(field="name").updated_at
    with indexed():
        party.code = ""
        party.save()
    assert rows(Party) == [(str(party.pk), "name", "acme")]
    assert SearchEntry.objects.get(field="name").updated_at == before  # norm unchanged
    with indexed():
        party.name = "Acme Corp"
        party.save()
    assert SearchEntry.objects.get(field="name").updated_at > before


def test_saves_inside_indexing_suspended_are_skipped(indexed):
    with indexed(), indexing_suspended():
        with indexing_suspended():
            Client.objects.create(name="Inner")
        skipped = Client.objects.create(name="Bulk")
    with indexed():
        kept = Client.objects.create(name="After")
    assert rows(Client) == [(str(kept.pk), "name", "after")]
    call_command("rebuild_search_index", stdout=StringIO())
    assert (str(skipped.pk), "name", "bulk") in rows(Client)


def test_indexing_suspended_is_lifted_after_an_error(indexed):
    with pytest.raises(ValueError), indexing_suspended():
        raise ValueError
    with indexed():
        kept = Client.objects.create(name="After")
    assert rows(Client) == [(str(kept.pk), "name", "after")]


def test_raw_saves_are_skipped(indexer, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks() as callbacks:
        from django.db.models.signals import post_save

        post_save.send(Client, instance=Client(pk=99, name="Raw"), created=True, raw=True)
    assert callbacks == []


def test_unindexed_models_are_skipped(indexed):
    from tests.testapp.models import Tag

    with indexed():
        Tag.objects.create(name="hidden")
    assert SearchEntry.objects.filter(kind="object").count() == 0


def test_multi_table_child_rows_belong_to_the_parent_admin(indexed):
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies", code="V-7", city="Cairo")
    # Vendor has no admin: its rows use Party's content type and Party's fields
    assert rows(Party) == [(str(vendor.pk), "code", "v-7"), (str(vendor.pk), "name", "nile supplies")]
    assert rows(Vendor) == []


def test_polymorphic_leaf_content_type(indexer):
    party = Party(pk=5, name="Leaf")
    vendor_ct = ContentType.objects.get_for_model(Vendor)
    party.polymorphic_ctype_id = vendor_ct.pk  # what django-polymorphic stores on the base row
    content_type, admin_model = indexer.row_target(party)
    assert (content_type, admin_model) == (vendor_ct, Party)


@override_settings(LANGUAGES=[("en", "English"), ("de", "German")])
def test_model_rows(indexer):
    indexer.refresh_model_rows()
    party_rows = SearchEntry.objects.filter(
        kind="model", content_type=ContentType.objects.get_for_model(Party)
    ).values_list("field", "language", "norm")
    # one row per folded text: "party" is both the verbose name and the model name; German repeats English
    assert sorted(party_rows) == [
        ("alias.0", "en", "suppliers"),
        ("verbose_name", "en", "party"),
        ("verbose_name_plural", "en", "parties"),
    ]
    indexer.refresh_model_rows()
    assert SearchEntry.objects.filter(kind="model").count() == len(indexer.model_entries())


def test_rebuild_batches_prunes_and_is_rerunnable(indexer):
    parties = [Party.objects.create(name=f"Party {i}") for i in range(5)]
    out = StringIO()
    call_command("rebuild_search_index", "--batch-size", "2", stdout=out)
    assert "processed 2/5 testapp.party" in out.getvalue()
    assert "processed 4/5 testapp.party" in out.getvalue()
    assert "processed 5/5 testapp.party" in out.getvalue()
    assert len(rows(Party)) == 5
    with indexing_suspended():
        Party.objects.filter(pk=parties[0].pk).delete()
    call_command("rebuild_search_index", "--model", "testapp.Party", stdout=StringIO())
    assert [pk for pk, _f, _n in rows(Party)] == sorted(str(p.pk) for p in parties[1:])
    call_command("rebuild_search_index", stdout=StringIO())
    assert len(rows(Party)) == 4  # a second run keeps unchanged rows


def test_rebuild_prunes_rows_of_fields_no_longer_indexed(indexer, monkeypatch):
    Party.objects.create(name="Acme", code="AC-1")
    call_command("rebuild_search_index", stdout=StringIO())
    monkeypatch.setattr(PartyAdmin, "get_search_index_fields", lambda self: ["name"], raising=False)
    call_command("rebuild_search_index", "--model", "testapp.party", stdout=StringIO())
    assert [f for _pk, f, _n in rows(Party)] == ["name"]


def test_rebuild_options(indexer):
    Party.objects.create(name="Acme")
    call_command("rebuild_search_index", "--models-only", stdout=StringIO())
    assert rows(Party) == [] and rows(Party, kind="model")
    with pytest.raises(CommandError, match="Not indexed: testapp.tag"):
        call_command("rebuild_search_index", "--model", "testapp.tag")
    with pytest.raises(CommandError, match="batch-size"):
        call_command("rebuild_search_index", "--batch-size", "0")


def test_rebuild_command_output_and_messages(indexer):
    Party.objects.create(name="Acme")
    out = StringIO()
    call_command("rebuild_search_index", "--batch-size", "1", stdout=out)
    assert out.getvalue().splitlines()[-1] == "rebuilt: testapp.client, testapp.sales, testapp.party, testapp.payment"
    assert rows(Party, kind="model")  # the object rebuild prunes object rows only
    out = StringIO()
    call_command("rebuild_search_index", "--model", "testapp.party", stdout=out)
    assert out.getvalue().splitlines()[-1] == "rebuilt: testapp.party"
    with pytest.raises(CommandError, match=r"^--batch-size must be at least 1\.$"):
        call_command("rebuild_search_index", "--batch-size", "0")
    indexed = "testapp.client, testapp.party, testapp.payment, testapp.sales"
    with pytest.raises(CommandError, match=rf"^Not indexed: testapp.tag. Indexed: {indexed}\.$"):
        call_command("rebuild_search_index", "--model", "testapp.tag")
    set_indexer(Indexer(sites=[]))
    with pytest.raises(CommandError, match=r"^Not indexed: testapp.party. Indexed: none\.$"):
        call_command("rebuild_search_index", "--model", "testapp.party")


def test_search_index_needs_an_action_and_takes_a_batch_size(indexer):
    with pytest.raises(CommandError):
        call_command("search_index")
    Party.objects.create(name="Acme")
    Party.objects.create(name="Acme 2")
    out = StringIO()
    call_command("search_index", "ensure", "--batch-size", "1", stdout=out)
    assert "processed 1/2 testapp.party" in out.getvalue()


def test_ensure_rebuilds_only_what_changed(indexer, monkeypatch):
    Party.objects.create(name="Acme", code="AC-1")
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "rebuilt: testapp.client, testapp.sales, testapp.party" in out.getvalue()
    assert SearchIndexState.objects.count() == 4  # Payment has no index fields but is tracked
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "rebuilt: nothing" in out.getvalue()
    monkeypatch.setattr(PartyAdmin, "get_search_index_fields", lambda self: ["name"], raising=False)
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "rebuilt: testapp.party" in out.getvalue()


def test_ensure_drops_models_no_longer_indexed(indexer):
    Party.objects.create(name="Acme")
    call_command("search_index", "ensure", stdout=StringIO())
    narrowed = Indexer(
        sites=[type(mcp_site)(mcp_site.api_site, name="narrow", resolve_excluded_models=["testapp.party"])]
    )
    from admin_api_mcp.contrib.search import indexer as indexer_module

    indexer_module.set_indexer(narrowed)
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "dropped testapp.party" in out.getvalue()
    assert rows(Party) == []
    assert not SearchIndexState.objects.filter(label="testapp.party").exists()


def test_ensure_refuses_an_unsafe_ctype(indexer, monkeypatch):
    from admin_api_mcp.contrib.search.engines import db

    monkeypatch.setattr(db, "database_ctype", lambda: "C")
    message = (
        "The database LC_CTYPE is 'C': pg_trgm finds no trigrams in non-ASCII words. "
        "Create the database with a UTF-8 locale such as C.UTF-8 or en_US.UTF-8."
    )
    with pytest.raises(CommandError) as raised:
        call_command("search_index", "ensure")
    assert str(raised.value) == message


def test_post_migrate_refreshes_model_rows(indexer):
    from admin_api_mcp.contrib.search.indexer import on_post_migrate

    SearchEntry.objects.all().delete()
    on_post_migrate()
    assert rows(Party, kind="model")


def test_api_search_fields_add_index_fields(indexer, monkeypatch):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    assert Indexer(sites=[mcp_site]).index_fields(Client) == ("name", "notes")


def test_polymorphic_ctype_of_a_removed_model(indexer):
    stale = ContentType.objects.create(app_label="gone", model="thing")
    party = Party(pk=5, name="Leaf")
    party.polymorphic_ctype_id = stale.pk
    assert indexer.row_target(party) == (None, None)


def test_a_model_without_an_indexed_admin_has_no_row_target(indexer):
    """An object whose model has no admin in the index (nor any ancestor) gets no rows, not an error."""
    assert Tag not in indexer.admins
    assert indexer.row_target(Tag(pk=1)) == (None, None)


def test_object_rows_skip_empty_fields_and_keep_the_raw_text(indexed):
    with indexed():
        party = Party.objects.create(name="", code="AC-1")
    assert rows(Party) == [(str(party.pk), "code", "ac-1")]
    assert SearchEntry.objects.filter(kind="object").values_list("language", "text").get() == ("", "AC-1")


def test_clearing_fields_drops_only_that_objects_rows(indexed):
    with indexed():
        client = Client.objects.create(name="Acme")
        party = Party.objects.create(pk=client.pk, name="Acme", code="AC-1")
        other = Party.objects.create(name="Other", code="OT-1")
    with indexed():
        party.name, party.code = "", ""
        party.save()
    assert rows(Party) == [(str(other.pk), "code", "ot-1"), (str(other.pk), "name", "other")]
    assert rows(Client) == [(str(client.pk), "name", "acme")]


def test_delete_removes_the_objects_rows_on_commit(indexed):
    with indexed():
        party = Party.objects.create(name="Acme", code="AC-1")
        other = Party.objects.create(name="Other")
    with indexed():
        party.delete()
        assert len(rows(Party)) == 3  # no commit yet, rows still there
    assert rows(Party) == [(str(other.pk), "name", "other")]


def test_queryset_delete_removes_each_objects_rows(indexed):
    with indexed():
        parties = [Party.objects.create(name=f"Party {i}") for i in range(3)]
    with indexed():
        Party.objects.filter(pk__in=[parties[0].pk, parties[1].pk]).delete()
    assert rows(Party) == [(str(parties[2].pk), "name", "party 2")]


def test_multi_table_child_delete_removes_its_rows_under_the_parent(indexed):
    with indexed():
        vendor = Vendor.objects.create(name="Nile Supplies", code="V-7")
    with indexed():
        vendor.delete()
    assert rows(Party) == []


def test_deletes_inside_indexing_suspended_are_skipped(indexed):
    with indexed():
        party = Party.objects.create(name="Acme")
    with indexed(), indexing_suspended():
        Party.objects.filter(pk=party.pk).delete()
    assert rows(Party) == [(str(party.pk), "name", "acme")]
    call_command("rebuild_search_index", stdout=StringIO())
    assert rows(Party) == []


@isolate_apps("tests.testapp")
def test_delete_through_the_concrete_model_removes_a_proxy_admins_rows(db, django_capture_on_commit_callbacks):
    """Rows written under a proxy's own admin go when the row is deleted through the concrete model."""

    class PartyProxy(Party):
        class Meta:
            proxy = True
            app_label = "testapp"

    proxies = admin.AdminSite(name="search_proxies")
    proxies.register(PartyProxy, PartyAdmin)
    site = AdminMcpSite(AdminApiSite(proxies, name="search_proxies_api"), name="search_proxies_mcp")
    set_indexer(Indexer(sites=[site]))
    try:
        with django_capture_on_commit_callbacks(execute=True):
            proxy = PartyProxy.objects.create(name="Acme")
        assert rows(PartyProxy) == [(str(proxy.pk), "name", "acme")]
        with django_capture_on_commit_callbacks(execute=True):
            Party.objects.filter(pk=proxy.pk).delete()
        assert rows(PartyProxy) == []
    finally:
        set_indexer(None)


def _delete_over_rest(client, user, sales):
    for sale in sales:
        assert client.delete(f"/api/v1/testapp/sales/{sale.pk}/").status_code == 200


def _delete_selected_over_rest(client, user, sales):
    payload = {"pks": [s.pk for s in sales], "confirm": True}
    url = "/api/v1/testapp/sales/actions/delete_selected/"
    assert client.post(url, data=json.dumps(payload), content_type="application/json").status_code == 200


def _delete_selected_over_mcp(client, user, sales):
    request = RequestFactory().post("/mcp/")
    request.user = user
    args = {"model": "testapp.sales", "action": "delete_selected", "ids": [s.pk for s in sales], "confirm": True}
    assert not testapp_mcp_site.call_tool(request, "run_action", args).is_error


def _delete_selected_in_the_admin(client, user, sales):
    data = {"action": "delete_selected", "_selected_action": [s.pk for s in sales], "post": "yes"}
    assert client.post("/admin/testapp/sales/", data).status_code == 302


@pytest.mark.parametrize(
    "delete", [_delete_over_rest, _delete_selected_over_rest, _delete_selected_over_mcp, _delete_selected_in_the_admin]
)
def test_deletes_through_the_api_mcp_and_admin_remove_rows(indexed, client, superuser, delete):
    with indexed():
        acme = Client.objects.create(name="Acme")
        sales = [Sales.objects.create(slug=f"S-{i}", client=acme) for i in range(3)]
    client.force_login(superuser)
    with indexed():
        delete(client, superuser, sales[:2])
    assert rows(Sales) == [(str(sales[2].pk), "slug", "s-2")]


def test_portable_upsert_matches_the_native_one(indexed, monkeypatch):
    from admin_api_mcp.contrib.search.engines import db

    monkeypatch.setattr(db, "UPSERT_VENDORS", ())  # the path for databases without ON CONFLICT
    with indexed():
        client = Client.objects.create(name="Acme")
        party = Party.objects.create(pk=client.pk, name="Acme", code="AC-1")
        other = Party.objects.create(name="Other")
    pk, other_pk = str(party.pk), str(other.pk)
    assert rows(Party) == sorted([(pk, "code", "ac-1"), (pk, "name", "acme"), (other_pk, "name", "other")])
    name = SearchEntry.objects.get(object_pk=pk, field="name", content_type__model="party")
    with indexed():
        party.name, party.code = "Acme Co", "AC-2"
        party.save()
    assert rows(Party) == sorted([(pk, "code", "ac-2"), (pk, "name", "acme co"), (other_pk, "name", "other")])
    assert rows(Client) == [(str(client.pk), "name", "acme")]
    renamed = SearchEntry.objects.get(object_pk=pk, field="name", content_type__model="party")
    assert renamed.updated_at > name.updated_at and renamed.indexed_at > name.indexed_at
    with indexed():
        party.save()  # same text: updated_at stays, indexed_at moves
    again = SearchEntry.objects.get(object_pk=pk, field="name", content_type__model="party")
    assert again.updated_at == renamed.updated_at and again.indexed_at > renamed.indexed_at
    code = SearchEntry.objects.get(object_pk=pk, field="code")
    assert (code.kind, code.text) == ("object", "AC-2")


def test_fingerprint_follows_the_engine(indexer, settings):
    before = indexer.fingerprint(Party)
    settings.ADMIN_API_SEARCH = {"ENGINES": {"db": {"BACKEND": "tests.test_search_engines.MemoryEngine"}}}
    assert indexer.fingerprint(Party) != before
    db_backend = "admin_api_mcp.contrib.search.engines.db.DatabaseEngine"
    settings.ADMIN_API_SEARCH = {"DEFAULT_ENGINE": "other", "ENGINES": {"other": {"BACKEND": db_backend}}}
    assert indexer.fingerprint(Party) not in (before, None)


def test_ensure_drops_state_of_a_removed_app(indexer):
    SearchIndexState.objects.create(label="gone.thing", fingerprint="x")
    out = StringIO()
    call_command("search_index", "ensure", stdout=out)
    assert "dropped gone.thing" in out.getvalue()
    assert not SearchIndexState.objects.filter(label="gone.thing").exists()


def test_index_failures_are_logged(indexer, monkeypatch, caplog):
    def boom(*args):
        raise RuntimeError("boom")

    party = Party.objects.create(name="Acme")
    monkeypatch.setattr(indexer, "index_object", boom)
    _index_saved(indexer, party)
    assert caplog.records[-1].getMessage() == f"search index: could not index testapp.party {party.pk!r}"
    monkeypatch.setattr(indexer, "unindex_object", boom)
    _unindex_deleted(indexer, {}, "testapp.party", "7")
    assert caplog.records[-1].getMessage() == "search index: could not unindex testapp.party '7'"
    monkeypatch.setattr(indexer, "delete_targets", boom)
    party.delete()
    assert caplog.records[-1].getMessage() == "search index: could not load the indexed models"
    monkeypatch.setattr(indexer, "refresh_model_rows", boom)
    on_post_migrate()
    assert caplog.records[-1].getMessage() == "search index: could not refresh the model rows"


def test_app_ready_twice_keeps_one_receiver_each(indexer, monkeypatch, django_capture_on_commit_callbacks):
    """Running the app's ready() again keeps SearchEntityBackend installed and connects no second
    post_save, post_delete or post_migrate receiver; post_migrate still only listens to this app."""
    config = django_apps.get_app_config("admin_api_mcp_search")
    refreshed = []
    monkeypatch.setattr(indexer, "refresh_model_rows", lambda: refreshed.append(1))

    def write_callbacks():
        with django_capture_on_commit_callbacks() as callbacks:
            Client.objects.create(name="Acme").delete()
        return len(callbacks)

    def migrate_refreshes(app_config):
        refreshed.clear()
        post_migrate.send(
            sender=app_config, app_config=app_config, verbosity=0, interactive=False, using="default", plan=[]
        )
        return len(refreshed)

    before = write_callbacks()
    config.ready()
    assert AdminMcpSite.entity_backend_class is SearchEntityBackend
    assert write_callbacks() == before
    assert migrate_refreshes(config) == 1
    assert migrate_refreshes(django_apps.get_app_config("testapp")) == 0


def test_a_transform_before_the_lookup_is_not_indexed():
    """``name__lower__exact`` compares a transformed value, so ``name`` is not indexed for it."""
    with register_lookup(models.CharField, Lower):
        assert local_field_name(Party, "name__lower__exact") is None


def test_none_values_make_no_row(indexer):
    """A field holding None is empty: no row, and it is listed for deletion."""
    party = Party(pk=5, name="Acme", code=None)
    entries, empty = indexer.object_entries(party, ContentType.objects.get_for_model(Party), Party)
    assert [(e.field, e.norm) for e in entries] == [("name", "acme")]
    assert empty == ["code"]


@override_settings(LANGUAGES=[("en", "English"), ("de", "German")])
def test_model_rows_hold_each_languages_translation(db):
    """Label rows are read under each language: Django's German "Gruppe" for auth.Group."""
    groups = admin.AdminSite(name="search_groups")
    groups.register(Group)
    site = AdminMcpSite(AdminApiSite(groups, name="search_groups_api"), name="search_groups_mcp", models={})
    rows = {(e.field, e.language, e.norm) for e in Indexer(sites=[site]).model_entries()}
    assert {("verbose_name", "de", "gruppe"), ("verbose_name_plural", "de", "gruppen")} <= rows


def test_get_indexer_builds_one_default_indexer():
    """Without set_indexer(), the signals and commands share one Indexer over every MCP site."""
    set_indexer(None)
    try:
        assert isinstance(get_indexer(), Indexer)
        assert get_indexer() is get_indexer()
    finally:
        set_indexer(None)


def test_batch_size_defaults_to_1000(indexer):
    """Both commands and the Indexer API flush every 1000 objects unless told otherwise
    (docs/mcp.md: ``--batch-size 1000``). A model without index fields processes 0 objects."""
    Party.objects.bulk_create(Party(name=f"P{i}") for i in range(1001))  # bulk_create sends no post_save
    runs = [
        lambda out: call_command("search_index", "ensure", stdout=out),
        lambda out: call_command("rebuild_search_index", "--model", "testapp.party", stdout=out),
        lambda out: indexer.rebuild(["testapp.party"], stdout=out),
        lambda out: indexer.rebuild_model(Party, stdout=out),
    ]
    for run in runs:
        out = StringIO()
        run(out)
        assert "processed 1000/1001 testapp.party" in out.getvalue()
    assert indexer.rebuild_model(Payment) == 0


@isolate_apps("tests.testapp")
def test_proxy_models_get_their_own_content_type(db):
    """A proxy model's rows use the proxy's content type, not the concrete model's."""

    class PartyProxy(Party):
        class Meta:
            proxy = True
            app_label = "testapp"

    assert content_type_of(PartyProxy).model == "partyproxy"


def test_sensitive_fields_stay_out_of_the_index(indexer, indexed, monkeypatch, settings):
    monkeypatch.setattr(testadmin.ClientAdmin, "api_search_fields", ["name", "notes"], raising=False)
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", ["notes"], raising=False)
    assert indexer.index_fields(Client) == ("name",)
    with indexed():
        client = Client.objects.create(name="Acme", notes="hunter2")
    assert rows(Client) == [(str(client.pk), "name", "acme")]
    monkeypatch.setattr(testadmin.ClientAdmin, "api_sensitive_fields", [], raising=False)
    settings.ADMIN_API_SENSITIVE_FIELDS = ["notes"]
    assert indexer.index_fields(Client) == ("name",)
