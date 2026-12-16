from django.urls import Resolver404, is_valid_path, resolve


def _is_mcp_endpoint_without_its_slash(request) -> bool:
    """True when ``request``'s path matches no URL and, with a trailing slash, the endpoint of an MCP site."""
    urlconf = getattr(request, "urlconf", None)
    if is_valid_path(request.path_info, urlconf):
        return False
    try:
        match = resolve(f"{request.path_info}/", urlconf)
    except Resolver404:
        return False
    return getattr(match.func, "mcp_endpoint", False)


class ApiRequestMiddleware:
    """Sets ``request.is_api``, ``request.is_mcp`` and ``request.is_dry_run`` to ``False`` on
    every request, and sends a POST to an MCP endpoint without its trailing slash to the endpoint.

    API views flip ``is_api`` to ``True``; MCP requests set ``is_api`` and ``is_mcp``; MCP
    ``dry_run`` writes set ``is_dry_run`` while the admin's validation runs (nothing is saved).
    With this middleware installed (system check ``admin_api_mcp.E001`` enforces it), admin code can
    use these flags directly (no ``getattr``).
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.is_api = False
        request.is_mcp = False
        request.is_dry_run = False
        slashless_post = request.method == "POST" and not request.path_info.endswith("/")
        if slashless_post and _is_mcp_endpoint_without_its_slash(request):
            # Django's redirect to the slash reaches the endpoint as a GET
            request.path_info += "/"
            request.path += "/"
        return self.get_response(request)
