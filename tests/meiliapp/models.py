"""Proxies of the test models that django-meili indexes, with its default primary key (the model's pk)."""

from django_meili.models import IndexMixin

from tests.testapp.models import Client, Party


class IndexedClient(IndexMixin, Client):
    """Name and notes in the index ``Client``, the name django-meili gives a model named Client."""

    class Meta:
        proxy = True

    class MeiliMeta(IndexMixin.MeiliMeta):
        index_name = "Client"
        searchable_fields = ("name", "notes")


class IndexedParty(IndexMixin, Party):
    """Name in the index ``Party``."""

    class Meta:
        proxy = True

    class MeiliMeta(IndexMixin.MeiliMeta):
        index_name = "Party"
        searchable_fields = ("name",)
