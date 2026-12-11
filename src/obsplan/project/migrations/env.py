from alembic import context

from obsplan.project.models import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online():
    connection = config.attributes["connection"]
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


run_migrations_online()
