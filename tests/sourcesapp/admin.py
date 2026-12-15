"""The admin and MCP sites of the source adapter tests: the admin redacts ``tax_id`` and shows the
north region only."""

from django.contrib import admin

from admin_api_mcp import AdminApiSite
from admin_api_mcp.mcp import AdminMcpSite

from .models import Customer, Product


class CustomerAdmin(admin.ModelAdmin):
    """Searches name, email and tax_id; the API redacts tax_id."""

    search_fields = ["name", "email", "tax_id"]
    api_sensitive_fields = ("tax_id",)

    def get_queryset(self, request):
        """The north region."""
        return super().get_queryset(request).filter(region="north")


class ProductAdmin(admin.ModelAdmin):
    """Searches name, from the core's own index."""

    search_fields = ["name"]


site = admin.AdminSite(name="sources_admin")
site.register(Customer, CustomerAdmin)
site.register(Product, ProductAdmin)
mcp_site = AdminMcpSite(AdminApiSite(site, name="sources_api"), name="sources_mcp")
