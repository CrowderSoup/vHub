"""Set up a household from a JSON file.

    manage.py seed_cpu --file household.json --admin <username>

The people, lists and vTodo ids are in the file, never in the code. Copy
apps/households/seed.example.json (made-up people, matching the fixture
source) to household.json, which git ignores, and edit it. A member may have
a "username" to link them to a user.

Safe to run again: it updates what's there. Users must have signed in once
(or been made with createsuperuser) before they can be linked. --admin links
the first member in the file, and gives that user Django admin access too.
"""

import json
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.households.models import Household, HouseholdList, HouseholdMember


class Command(BaseCommand):
    help = "Create or update a household from a JSON file."

    def add_arguments(self, parser):
        # Required, so the example's names can't replace a real household's by accident.
        parser.add_argument("--file", required=True, help="The household, as in apps/households/seed.example.json.")
        parser.add_argument("--admin", help="Username to link to the first member, with Django admin access.")

    @transaction.atomic
    def handle(self, *args, **opts):
        User = get_user_model()
        try:
            data = json.loads(Path(opts["file"]).read_text())
        except (OSError, ValueError) as error:
            raise CommandError(f"Can't read {opts['file']}: {error}") from error
        household, _ = Household.objects.update_or_create(
            slug=data["slug"],
            defaults={
                key: data[key] for key in ("name", "timezone", "vtodo_workspace_id", "vtodo_chore_project_ids")
            },
        )
        for order, row in enumerate(data["members"]):
            is_owner = order == 0 and bool(opts.get("admin"))
            username = opts["admin"] if is_owner else row.get("username")
            user = None
            if username:
                user = User.objects.filter(username=username).first()
                if user is None:
                    raise CommandError(f"No user {username!r}. Sign in once, or createsuperuser.")
            member, _ = HouseholdMember.objects.update_or_create(
                household=household,
                vtodo_assignee_id=row["vtodo_assignee_id"],
                defaults={
                    "display_name": row["name"],
                    "role": HouseholdMember.Role(row["role"]),
                    "color": row["color"],
                    "sort_order": order,
                },
            )
            if user is not None and member.user_id != user.pk:
                member.user = user
                member.save(update_fields=["user"])
            if is_owner and not (user.is_staff and user.is_superuser):
                user.is_staff = user.is_superuser = True
                user.save(update_fields=["is_staff", "is_superuser"])
        for order, row in enumerate(data["lists"]):
            HouseholdList.objects.update_or_create(
                household=household,
                vjournal_list_id=row["id"],
                defaults={"title_override": row["title"], "sort_order": order},
            )
        self.stdout.write(self.style.SUCCESS(f"{household.name}: {household.members.count()} members, {household.lists.count()} lists"))
