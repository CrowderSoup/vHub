from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """A person who signs in to vHub web (through Pocket ID).

    Kids on the hub don't need one: a HouseholdMember can exist without a user.
    """
