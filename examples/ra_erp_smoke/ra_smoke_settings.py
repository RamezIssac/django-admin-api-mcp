from tests.settings import *

INSTALLED_APPS = INSTALLED_APPS + ["admin_api_mcp"]
MIDDLEWARE = MIDDLEWARE + ["admin_api_mcp.middleware.ApiRequestMiddleware"]
ROOT_URLCONF = "ra_smoke_urls"
USE_TZ = True
