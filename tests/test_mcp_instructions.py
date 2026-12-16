"""Per-user MCP instructions: an admin-set text added to the server instructions at initialize."""

import pytest
from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser

from admin_api_mcp import AdminApiSite
from admin_api_mcp.admin import ApiTokenAdmin, McpUserInstructionsAdmin
from admin_api_mcp.mcp import AdminMcpSite
from admin_api_mcp.mcp.sites import (
    DEFAULT_INSTRUCTIONS,
    READ_ONLY_INSTRUCTIONS,
    TRIMMED_NOTE,
    USER_INSTRUCTIONS_HEADING,
)
from admin_api_mcp.models import ApiToken, McpUserInstructions
from tests.testapp.admin import site as admin_site
from tests.urls import api_site


@pytest.fixture
def mcp():
    return AdminMcpSite(api_site)


def instructions_for(rf, mcp, user):
    request = rf.post("/mcp/")
    request.user = user
    return mcp.get_instructions(request)


def instruct(user, text):
    return McpUserInstructions.objects.create(user=user, instructions=text)


def test_no_row_sends_the_site_instructions(rf, mcp, superuser, django_assert_num_queries):
    instruct(get_user_model().objects.create_user("other", "o@x.io", "pw"), "Answer in German.")
    with django_assert_num_queries(1):
        assert instructions_for(rf, mcp, superuser) == DEFAULT_INSTRUCTIONS


def test_anonymous_user_gets_the_site_instructions_without_a_query(rf, mcp, db, django_assert_num_queries):
    with django_assert_num_queries(0):
        assert instructions_for(rf, mcp, AnonymousUser()) == DEFAULT_INSTRUCTIONS


def test_the_users_instructions_follow_the_site_instructions(rf, superuser):
    instruct(superuser, "Answer in Arabic. I am a developer: model paths and field names are fine.")
    other = get_user_model().objects.create_user("other", "o@x.io", "pw")
    instruct(other, "Answer in German.")
    mcp = AdminMcpSite(api_site, instructions="Site rules.")
    assert instructions_for(rf, mcp, superuser) == (
        "Site rules.\nInstructions for this user (they win where they differ from the above):\n"
        "Answer in Arabic. I am a developer: model paths and field names are fine."
    )


@pytest.mark.parametrize("extra, cut", [(0, False), (1, True)])
def test_instructions_are_cut_past_the_limit_with_a_note(rf, superuser, extra, cut):
    mcp = AdminMcpSite(api_site, instructions="Site rules.")
    limit = mcp.instructions_max_length
    head = f"Site rules.\n{USER_INSTRUCTIONS_HEADING}\n"
    instruct(superuser, "x" * (limit + extra - len(head)))
    text = instructions_for(rf, mcp, superuser)
    assert len(text) == limit
    expected = (
        head + "x" * (limit - len(head) - len(TRIMMED_NOTE)) + TRIMMED_NOTE if cut else head + "x" * (limit - len(head))
    )
    assert text == expected


def test_long_site_instructions_are_cut_without_a_user_row(rf, superuser):
    mcp = AdminMcpSite(api_site, instructions="y" * 5000)
    assert instructions_for(rf, mcp, superuser) == "y" * (4096 - len(TRIMMED_NOTE)) + TRIMMED_NOTE


WRITE_WORDS = ("create", "update_object", "delete_object", "run_action", "dry_run", "confirm", "writ")


def test_default_instructions_number_the_write_items():
    """A site that writes keeps the items on dry runs, confirm tokens and previews."""
    lines = DEFAULT_INSTRUCTIONS.splitlines()
    assert [line[:2] for line in lines[2:8]] == ["1.", "2.", "3.", "4.", "5.", "6."]
    assert lines[4].startswith("3. Prefer dry_run=true (validation only) before create_object/update_object;")
    assert lines[5].startswith("4. delete_object and run_action preview unless confirm=true;")
    assert "for a write, only when match is 'exact' or 'exact_code', else ask." in lines[7]
    assert lines[8] == "Errors use the REST envelope (error, detail, fields, non_field_errors, inlines)."
    assert len(lines) == 9


def test_read_only_instructions_leave_the_write_items_out():
    """A read-only site's instructions name no write tool, dry run or confirm token, and number what is left."""
    lines = READ_ONLY_INSTRUCTIONS.splitlines()
    assert not [word for word in WRITE_WORDS if word in READ_ONLY_INSTRUCTIONS]
    assert lines[:2] == DEFAULT_INSTRUCTIONS.splitlines()[:2]
    assert lines[2:] == [
        "1. list_models shows what you can access; this server reads and changes nothing.",
        "2. Call describe_model before filtering: filters, lookups, sortable columns.",
        (
            "3. Custom views (reports, statements) are under 'views' in list_models, parameters in describe_model; "
            "run them with run_view or their own tool."
        ),
        (
            "4. Resolve names the user typed with resolve_entities before you filter or report. Note: pass those IDs "
            "as describe_model's filter for that kind of record (e.g. 'client'), not as 'search' text, because search "
            "does not look into related records; an empty search returns 'searched_fields' and 'id_filters'. A word "
            "naming a kind of record ('invoices') resolves under 'models': use it with list_objects or its views. "
            "'unique': use it and name its label. 'ambiguous': ask which one before running anything (not a run per "
            "candidate), listing each candidate's label and the kind of record. 'none': say nothing matched and ask "
            "whether to run it for everyone; run nothing more."
        ),
        "Errors use the REST envelope (error, detail, fields).",
    ]


def test_a_read_only_site_sends_the_read_only_instructions(rf, superuser):
    """read_only=True swaps the default text; the site's own text and the user's follow unchanged."""
    assert instructions_for(rf, AdminMcpSite(api_site, read_only=True), superuser) == READ_ONLY_INSTRUCTIONS
    assert instructions_for(rf, AdminMcpSite(api_site), superuser) == DEFAULT_INSTRUCTIONS

    class ReportsSite(AdminMcpSite):
        """A site that adds its own lines after the default instructions."""

        instructions = DEFAULT_INSTRUCTIONS + "\n7. Reports: run_report."

    instruct(superuser, "Answer in Arabic.")
    assert instructions_for(rf, ReportsSite(api_site, read_only=True), superuser) == (
        f"{READ_ONLY_INSTRUCTIONS}\n7. Reports: run_report.\n{USER_INSTRUCTIONS_HEADING}\nAnswer in Arabic."
    )
    assert instructions_for(rf, ReportsSite(api_site), superuser).startswith(DEFAULT_INSTRUCTIONS + "\n7. Reports")
    own = AdminMcpSite(api_site, read_only=True, instructions="Only this.")
    assert instructions_for(rf, own, superuser) == f"Only this.\n{USER_INSTRUCTIONS_HEADING}\nAnswer in Arabic."


def test_instructions_are_not_exposed_through_mcp(rf, mcp, superuser):
    row = instruct(superuser, "secret")
    request = rf.post("/mcp/")
    request.user = superuser
    out = mcp.call_tool(request, "list_models", {}).data
    assert "admin_api_mcp.mcpuserinstructions" not in {m["model"] for m in out["models"]}
    result = mcp.call_tool(request, "get_object", {"model": "admin_api_mcp.mcpuserinstructions", "id": row.pk})
    assert result.is_error and result.data["detail"] == "This kind of record is not available here."


def test_instructions_go_with_the_user(superuser):
    instruct(superuser, "bye")
    superuser.delete()
    assert not McpUserInstructions.objects.exists()


def test_api_site_registers_its_admins_once():
    assert isinstance(admin_site._registry[McpUserInstructions], McpUserInstructionsAdmin)
    fresh = admin.AdminSite(name="instructions_fresh")
    AdminApiSite(fresh, name="instructions_fresh_api")
    assert isinstance(fresh._registry[McpUserInstructions], McpUserInstructionsAdmin)
    assert isinstance(fresh._registry[ApiToken], ApiTokenAdmin)

    class OwnInstructionsAdmin(admin.ModelAdmin):
        pass

    own = admin.AdminSite(name="instructions_own")
    own.register(McpUserInstructions, OwnInstructionsAdmin)
    AdminApiSite(own, name="instructions_own_api")
    assert type(own._registry[McpUserInstructions]) is OwnInstructionsAdmin


def test_only_superusers_edit_instructions(client, superuser):
    from django.contrib.auth.models import Permission

    staff = get_user_model().objects.create_user("editor", "e@x.io", "pw", is_staff=True)
    staff.user_permissions.add(*Permission.objects.filter(codename__endswith="mcpuserinstructions"))
    row = instruct(superuser, "Act on any request.")
    base = "/admin/admin_api_mcp/mcpuserinstructions/"
    client.force_login(staff)
    for url in (base, f"{base}add/", f"{base}{row.pk}/change/", f"{base}{row.pk}/delete/"):
        assert client.get(url).status_code == 403, url
    client.force_login(superuser)
    for url in (base, f"{base}add/", f"{base}{row.pk}/change/"):
        assert client.get(url).status_code == 200, url
