"""Commands for the first setup:  flask --app app create-user ...  /  load-training ..."""
import click

from . import get_model, storage
from .inference import InputError
from .security import MIN_PASSWORD_LENGTH, hash_password


def register_cli(app):
    @app.cli.command("create-user")
    @click.argument("role", type=click.Choice(["neurologist", "admin"]))
    @click.argument("username")
    @click.password_option()
    def create_user(role, username, password):
        """Create a neurologist or an administrator. Patients are registered by their neurologist."""
        if len(password) < MIN_PASSWORD_LENGTH:
            raise click.ClickException(f"the password must have at least {MIN_PASSWORD_LENGTH} characters")
        db = storage.get_db()
        if storage.get_user_by_username(db, username):
            raise click.ClickException("this username already exists")
        storage.create_user(db, username, hash_password(password), role)
        storage.audit(db, "cli", "-", "user_created", f"{role} {username}")
        click.echo(f"created {role} '{username}'")

    @app.cli.command("load-training")
    @click.argument("csv_path", type=click.Path(exists=True, dir_okay=False))
    def load_training(csv_path):
        """Load the data the active model was trained on (dev_set.csv). Needed before retraining."""
        db = storage.get_db()
        if storage.training_summary(db):
            raise click.ClickException("training data already loaded")
        model = get_model()
        if model is None:
            raise click.ClickException("no model is loaded")
        try:
            with open(csv_path, "rb") as f:
                X, y = model.parse_csv_labelled(f.read())
        except InputError as exc:
            raise click.ClickException(exc.message)
        storage.add_training_cases(db, X, y, "development")
        storage.audit(db, "cli", "-", "training_loaded", f"{len(y)} cases")
        click.echo(f"loaded {len(y)} training cases ({int(y.sum())} P, {int((1 - y).sum())} H)")

    @app.cli.command("classify-pending")
    def classify_pending_command():
        """Classify the tests that were received but not classified (recovery after a failure)."""
        from .web import classify_pending
        model = get_model()
        if model is None:
            raise click.ClickException("no model is loaded")
        db = storage.get_db()
        before = len(storage.pending_tests(db))
        done = classify_pending(db, model)
        storage.audit(db, "cli", "-", "pending_classified", f"{done} of {before}")
        click.echo(f"classified {done} of {before} pending tests")
