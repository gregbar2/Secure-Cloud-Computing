"""Commands of the panels service: load-training (first setup) and classify-pending (recovery)."""
import click

from .app import get_model

from common import storage
from common.inference import InputError


def register_cli(app):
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
        db = storage.get_db()
        before = len(storage.pending_tests(db))
        done = classify_pending(db)
        storage.audit(db, "cli", "-", "pending_classified", f"{done} of {before}")
        click.echo(f"classified {done} of {before} pending tests")
