"""Models held by a search index the project already runs (the read-only source adapters)."""

from django.db import models
from modelsearch import index


class Customer(index.Indexed, models.Model):
    """Held by modelsearch: ``name`` for words and prefixes, ``tax_id`` for words (the admin redacts it)."""

    name = models.CharField(max_length=100)
    email = models.CharField(max_length=100, blank=True)
    tax_id = models.CharField(max_length=20, blank=True)
    region = models.CharField(max_length=20, default="north")

    search_fields = [
        index.SearchField("name"),
        index.AutocompleteField("name"),
        index.SearchField("tax_id"),
        index.FilterField("region"),
    ]

    def __str__(self):
        """The name."""
        return self.name


class Product(models.Model):
    """In no index of the project's own."""

    name = models.CharField(max_length=100)

    def __str__(self):
        """The name."""
        return self.name
