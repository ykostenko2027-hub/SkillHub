from django.core.management.base import BaseCommand, CommandError
from learning.models import UserRole
from learning.repositories import UserRepository


class Command(BaseCommand):
    def add_arguments(self, parser):
        parser.add_argument("email", type=str)

    def handle(self, *args, **options):
        email = options["email"].strip().lower()
        user = UserRepository.get_by_email(email)
        if user is None:
            raise CommandError(f"User with email '{email}' does not exist.")
        UserRepository.grant_role(user.id, UserRole.ADMIN)
        self.stdout.write(self.style.SUCCESS(f"Granted Admin role to {email}"))
