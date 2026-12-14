from django.urls import path

from admin_api_mcp import AdminApiSite
from admin_api_mcp.errors import Throttled
from admin_api_mcp.mcp import AdminMcpSite
from tests.testapp.admin import site
from tests.testapp.files_admin import files_api_site


class ThrottlingApiSite(AdminApiSite):
    """The test app's API site: a request with ``X-Test-Throttle`` is throttled (the wire contract's 429 probes)."""

    def throttle(self, request, operation):
        """Refuse requests that carry ``X-Test-Throttle``."""
        if "X-Test-Throttle" in request.headers:
            raise Throttled(retry_after=30)


api_site = ThrottlingApiSite(admin_site=site)
mcp_site = AdminMcpSite(api_site, server_name="testapp")

urlpatterns = [
    path("admin/", site.urls),
    path("api/", api_site.urls),
    path("mcp/", mcp_site.urls),
    path("files-api/", files_api_site.urls),
]
