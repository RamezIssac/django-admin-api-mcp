"""Copy an install's data from the labels of 0.1.0a3 and earlier (``admin_api``, ``admin_api_search``)
to ``admin_api_mcp`` and ``admin_api_mcp_search``. Steps and order: CHANGELOG, 0.1.0a4.

    python manage.py migrate_from_admin_api --dry-run
    python manage.py migrate_from_admin_api
    python manage.py migrate
"""

from django.apps import apps
from django.core.management.base import BaseCommand
from django.core.management.color import no_style
from django.db import DEFAULT_DB_ALIAS, connections, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.migrations.recorder import MigrationRecorder

LABELS = {"admin_api_mcp": "admin_api", "admin_api_mcp_search": "admin_api_search"}  # new label: old label
DERIVED = {"admin_api_mcp_search"}  # the search index: rebuilt, not copied (post_migrate rewrites its model rows)


class Command(BaseCommand):
    help = (
        "Copy the tables, migration history, content types, permissions and admin log entries of the old "
        "admin_api labels to admin_api_mcp. Idempotent; old data stays in place. Run it before migrate."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Print what would be copied and write nothing.")
        parser.add_argument("--database", default=DEFAULT_DB_ALIAS)

    def handle(self, dry_run, database, **options):
        self.dry_run = dry_run
        self.connection = connections[database]
        self.using = database
        recorder = MigrationRecorder(self.connection)
        for new_label, old_label in LABELS.items():
            applied = set()
            if recorder.has_table():
                applied = set(recorder.migration_qs.filter(app=old_label).values_list("name", flat=True))
            if new_label not in apps.app_configs:
                if applied:
                    self.stdout.write(f"{old_label}: skipped, {new_label} is not in INSTALLED_APPS.")
                continue
            self.migrate_schema(new_label, applied)
            if new_label not in DERIVED:
                self.copy_rows(new_label, old_label)
            elif applied:
                self.stdout.write(f"{old_label}: rows not copied, run `manage.py search_index ensure` after migrate.")
            self.copy_content_types(new_label, old_label)
        if dry_run:
            self.stdout.write("Dry run: nothing was written.")
        else:
            self.stdout.write("Done. The old tables and rows are left in place. Next: manage.py migrate.")

    def say(self, text):
        self.stdout.write(("would " if self.dry_run else "") + text)

    def migrate_schema(self, new_label, applied):
        """Apply the new app's migrations up to the last one the old app had applied."""
        executor = MigrationExecutor(self.connection)
        names = sorted(name for name in applied if (new_label, name) in executor.loader.graph.nodes)
        if not names or (new_label, names[-1]) in executor.loader.applied_migrations:
            return
        target = [(new_label, names[-1])]
        plan = executor.migration_plan(target)
        self.say(f"migrate {new_label} to {names[-1]}: {', '.join(m.name for m, _backwards in plan)}")
        if not self.dry_run:
            executor.migrate(target, plan=plan)

    def copy_rows(self, new_label, old_label):
        """Copy each old table's rows, primary keys included, that the new table does not have yet."""
        introspection, quote = self.connection.introspection, self.connection.ops.quote_name
        with self.connection.cursor() as cursor:
            tables = set(introspection.table_names(cursor))
        for model in apps.get_app_config(new_label).get_models():
            new_table = model._meta.db_table
            old_table = old_label + new_table.removeprefix(new_label)
            if old_table not in tables:
                continue
            if new_table not in tables and not self.dry_run:
                self.stdout.write(f"skipped {old_table}: no {new_table} table, run migrate first.")
                continue
            with self.connection.cursor() as cursor:
                old_columns = {c.name for c in introspection.get_table_description(cursor, old_table)}
            columns = ", ".join(quote(f.column) for f in model._meta.local_concrete_fields if f.column in old_columns)
            pk = quote(model._meta.pk.column)
            source = f"FROM {quote(old_table)}"
            if new_table in tables:
                source += f" WHERE {pk} NOT IN (SELECT {pk} FROM {quote(new_table)})"
            with transaction.atomic(using=self.using), self.connection.cursor() as cursor:
                cursor.execute(f"SELECT COUNT(*) {source}")
                (count,) = cursor.fetchone()
                self.say(f"copy {count} rows {old_table} -> {new_table}")
                if count and not self.dry_run:
                    cursor.execute(f"INSERT INTO {quote(new_table)} ({columns}) SELECT {columns} {source}")
                    for sql in self.connection.ops.sequence_reset_sql(no_style(), [model]):
                        cursor.execute(sql)

    def copy_content_types(self, new_label, old_label):
        if not apps.is_installed("django.contrib.contenttypes"):
            return
        from django.contrib.contenttypes.models import ContentType

        content_types = ContentType.objects.db_manager(self.using)
        with transaction.atomic(using=self.using):
            for old in content_types.filter(app_label=old_label).order_by("model"):
                new = content_types.filter(app_label=new_label, model=old.model).first()
                if new is None:
                    self.say(f"create content type {new_label}.{old.model}")
                    if not self.dry_run:
                        new = content_types.create(app_label=new_label, model=old.model)
                self.copy_permissions(old, new, new_label)
                self.move_log_entries(old, new, new_label)
        ContentType.objects.clear_cache()

    def copy_permissions(self, old_ct, new_ct, new_label):
        """Copy the old content type's permissions and their user and group grants; ``new_ct`` is None
        in a dry run that would create it."""
        if not apps.is_installed("django.contrib.auth"):
            return
        from django.contrib.auth.models import Permission

        perms = Permission.objects.using(self.using)
        for old in perms.filter(content_type=old_ct).order_by("codename"):
            new = perms.filter(content_type=new_ct, codename=old.codename).first() if new_ct else None
            if new is None:
                self.say(f"create permission {new_label}.{old.codename}")
                if not self.dry_run:
                    new = perms.create(content_type=new_ct, codename=old.codename, name=old.name)
            for relation in (getattr(Permission, "user_set", None), getattr(Permission, "group_set", None)):
                if relation is None:  # a custom user model without PermissionsMixin
                    continue
                holder = relation.field.m2m_field_name()  # "user" (or the custom user model's name), "group"
                through = relation.through.objects.using(self.using)
                holders = set(through.filter(permission=old).values_list(f"{holder}_id", flat=True))
                if new is not None:
                    holders -= set(through.filter(permission=new).values_list(f"{holder}_id", flat=True))
                if holders:
                    self.say(f"grant {new_label}.{old.codename} to {len(holders)} {holder}(s)")
                    if not self.dry_run:
                        rows = [relation.through(permission=new, **{f"{holder}_id": pk}) for pk in holders]
                        through.bulk_create(rows)

    def move_log_entries(self, old_ct, new_ct, new_label):
        if not apps.is_installed("django.contrib.admin"):
            return
        from django.contrib.admin.models import LogEntry

        entries = LogEntry.objects.using(self.using).filter(content_type=old_ct)
        count = entries.count()
        if count:
            self.say(f"move {count} admin log entries {old_ct.app_label}.{old_ct.model} -> {new_label}")
            if not self.dry_run:
                entries.update(content_type=new_ct)
