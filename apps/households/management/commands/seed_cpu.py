"""Set up the CPU household as the vHub Design describes it (Phase 0).

    manage.py seed_cpu --admin <username> [--member <username> ...]

Safe to run again: it updates what's there. Users must have signed in once
(or been made with createsuperuser) before they can be linked. The --admin
user also gets Django admin access, which is where households are set up
until vHub web has its own household pages.
"""

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from apps.households.models import Household, HouseholdList, HouseholdMember

MEMBERS = [
    # display name, vTodo assignee id, role, colour
    ("Aaron", 1, HouseholdMember.Role.ADMIN, "#0F766E"),
    ("Avery", 3, HouseholdMember.Role.ADMIN, "#C3722C"),
    ("Eloise", 4, HouseholdMember.Role.KID, "#7C5CC4"),
    ("Rosa", 5, HouseholdMember.Role.KID, "#D0507A"),
]
LISTS = [
    ("aaaaaaaa-0000-4000-8000-000000000001", "Grocery"),
    ("aaaaaaaa-0000-4000-8000-000000000002", "Costco"),
]


class Command(BaseCommand):
    help = "Create or update the CPU household."

    def add_arguments(self, parser):
        parser.add_argument("--admin", help="Username to link to Aaron's membership.")
        parser.add_argument("--avery", help="Username to link to Avery's membership.")

    @transaction.atomic
    def handle(self, *args, **opts):
        User = get_user_model()
        household, _ = Household.objects.update_or_create(
            slug="cpu",
            defaults={
                "name": "CPU",
                "timezone": "America/Denver",
                "vtodo_workspace_id": 4,
                "vtodo_chore_project_ids": [1],
            },
        )
        links = {"Aaron": opts.get("admin"), "Avery": opts.get("avery")}
        for order, (name, assignee, role, color) in enumerate(MEMBERS):
            user = None
            if links.get(name):
                user = User.objects.filter(username=links[name]).first()
                if user is None:
                    raise CommandError(f"No user {links[name]!r}. Sign in once, or createsuperuser.")
            member, _ = HouseholdMember.objects.update_or_create(
                household=household,
                vtodo_assignee_id=assignee,
                defaults={"display_name": name, "role": role, "color": color, "sort_order": order},
            )
            if user is not None and member.user_id != user.pk:
                member.user = user
                member.save(update_fields=["user"])
            if user is not None and name == "Aaron" and not (user.is_staff and user.is_superuser):
                user.is_staff = user.is_superuser = True
                user.save(update_fields=["is_staff", "is_superuser"])
        for order, (list_id, title) in enumerate(LISTS):
            HouseholdList.objects.update_or_create(
                household=household,
                vjournal_list_id=list_id,
                defaults={"title_override": title, "sort_order": order},
            )
        self.stdout.write(self.style.SUCCESS(f"{household.name}: {household.members.count()} members, {household.lists.count()} lists"))
